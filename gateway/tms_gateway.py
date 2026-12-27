import time
import random
import uuid
import threading
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import requests

_BASE_URL = "https://d2fx6o52qv8n2b.cloudfront.net"

class TMSGateway:

    def __init__(self, api_key):

        if not api_key:
            raise ValueError("TMS API key is required")

        self.base_url = _BASE_URL
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"
        })

        self.max_retries = 3

        #Conservative pacing: below 30 requests/minute.
        self.min_interval = 2.1
        self.next_request_time = 0.0
        self.lock = threading.Lock()

    #-----------Rate Limiting------------

    def _rate_limit(self):

        with self.lock:
            now = time.monotonic()

            delay = max(
                0,
                self.next_request_time - now
            )

            if delay:
                time.sleep(delay)

            self.next_request_time = (
                time.monotonic() + self.min_interval
            )

    #----------Retry Delay-----------

    def _retry_delay(self, response, attempt):

        #Respect retry-after when provided.
        if response is not None:

            retry_after = response.headers.get(
                "Retry-After"
            )

            if retry_after:
                try:
                    return max(0, float(retry_after))

                except ValueError:
                    try:
                        retry_date = parsedate_to_datetime(
                            retry_after
                        )

                        now = datetime.now(timezone.utc)

                        return max(
                            0,
                            (retry_date - now).total_seconds()
                        )

                    except (ValueError, TypeError):
                        pass

        return min(
            30,
            (2 ** attempt) + random.uniform(0,1)
        )

    #----------Common Request Handler------------

    def _request(
            self,
            method,
            endpoint,
            params = None,
            data = None,
            idempotency_key = None
    ):

        url = self.base_url + endpoint

        headers = {}

        if method == "POST":

            if not idempotency_key:
                raise ValueError("POST requests require an idempotency key")
            headers["Idempotency-Key"] = idempotency_key

        for attempt in range(self.max_retries + 1):

            self._rate_limit()

            try:

                response = self.session.request(
                    method = method,
                    url = url,
                    params = params,
                    json = data,
                    headers = headers,
                    timeout = (5,15)
                )

            except requests.RequestException as exc:

                if attempt == self.max_retries:
                    raise RuntimeError(
                        f"TMS request failed after {attempt + 1} attempts: {exc}"
                    ) from exc

                time.sleep(self._retry_delay(None, attempt))
                continue

            #Retry temporary errors
            if response.status_code == 429 or (
                500 <= response.status_code < 600
            ):
                if attempt == self.max_retries:
                    response.raise_for_status()

                time.sleep(self._retry_delay(response, attempt))

                continue

            #Raise errors like 400, 401, 404
            response.raise_for_status()

            if not response.content:
                return{}

            return response.json()
        
        return RuntimeError("Request failed after retries")

    # --------Get NDR------

    def get_ndr(
            self,
            status = "open",
            page = 1,
            per_page = 50
    ):
        return self._request(
            method = "GET",
            endpoint = "/v1/ndr",
            params = {
                "status": status,
                "page": page,
                "per_page": per_page
            }
        )

    #---------Get all NDR Pages----------

    def iter_ndr_pages(self, status="open"):
        page = 1

        while True:

            result = self.get_ndr(
                status = status,
                page = page
            )

            yield result

            next_page = result.get("next_page")

            if next_page == None:
                break

            next_page = int(next_page)

            if next_page <= page:
                raise ValueError("Invalid NDR pagination response")

            page = next_page

    #--------Get shipment----------

    def get_shipment(self, awb):

        return self._request(
            method = "GET",
            endpoint = f"/v1/shipments/{awb}"
        )

    #--------Check Pincode---------

    def check_pincode(self, pincode):

        return self._request(
            method = "GET",
            endpoint = f"/v1/pincodes/{pincode}"
        )

    #---------Reattempt delivery--------

    def reattempt_delivery(
            self,
            awb,
            date,
            slot,
            note="",
            idempotency_key = None
    ):
        if not idempotency_key:
            idempotency_key = str(uuid.uuid4())

        return self._request(
            method = "POST",
            endpoint = f"/v1/shipments/{awb}/reattempt",
            data = {
                "date": date,
                "slot": slot,
                "note": note
            },
            idempotency_key=idempotency_key
        )

    #--------Opt out------

    def opt_out(
            self,
            awb,
            idempotency_key = None
    ):
        if not idempotency_key:
            idempotency_key = str(uuid.uuid4())

        return self._request(
            method = "POST",
            endpoint = f"/v1/shipments/{awb}/opt-out",
            data = {},
            idempotency_key=idempotency_key
        )

    # ==========================================
    # ADDRESS UPDATE
    # ==========================================

    def update_address(
        self,
        awb,
        line1,
        landmark,
        city,
        pincode,
        idempotency_key
    ):

        return self._request(
            method="POST",
            endpoint=f"/v1/shipments/{awb}/address",
            data={
                "line1": line1,
                "landmark": landmark,
                "city": city,
                "pincode": pincode
            },
            idempotency_key=idempotency_key
        )


    # ==========================================
    # PAYMENT MODE CHANGE
    # ==========================================

    def change_payment_mode(
        self,
        awb,
        idempotency_key
    ):

        return self._request(
            method="POST",
            endpoint=f"/v1/shipments/{awb}/payment-mode",
            data={
                "mode": "prepaid"
            },
            idempotency_key=idempotency_key
        )


    # ==========================================
    # RETURN TO ORIGIN
    # ==========================================

    def request_rto(
        self,
        awb,
        reason,
        idempotency_key
    ):

        return self._request(
            method="POST",
            endpoint=f"/v1/shipments/{awb}/rto",
            data={
                "reason": reason
            },
            idempotency_key=idempotency_key
        )

    #--------Close connections-------

    def close(self):
        self.session.close()