import os
import requests
from dotenv import load_dotenv

load_dotenv()

NDR_API_KEY = os.getenv("NDR_API_KEY")
BASE_URL = "https://d2fx6o52qv8n2b.cloudfront.net"
headers = {
        "Authorization": f"Bearer {NDR_API_KEY}"
    }

def get_shipment(awb):
    if not NDR_API_KEY:
        raise RuntimeError("NDR_API_KEY is missing")

    if not awb or not isinstance(awb, str):
        raise ValueError("A valid AWB is required")

    url = f"{BASE_URL}/v1/shipments/{awb.strip()}"
    response = requests.get(url, headers=headers, timeout=10)

    if response.status_code == 404:
        raise LookupError(
            f"Shipment {awb!r} was not found for this tenant API key"
        )

    response.raise_for_status()
    return response.json()


def get_open_ndrs(page=1, per_page=50):
    response = requests.get(
        f"{BASE_URL}/v1/ndr",
        headers=headers,
        params={"status": "open", "page": page, "per_page": per_page},
        timeout=10,
    )
    response.raise_for_status()
    return response.json()


if __name__ == "__main__":
    if not NDR_API_KEY:
        raise RuntimeError("NDR_API_KEY is missing")

    ndr_page = get_open_ndrs()

    # Support common pagination/list response shapes.
    ndrs = (
        ndr_page.get("items")
        or ndr_page.get("events")
        or ndr_page.get("data")
        or (ndr_page if isinstance(ndr_page, list) else [])
    )

    if not ndrs:
        print("No open NDR shipments found")
    else:
        awb = ndrs[0]["awb"]
        print(f"Fetching tenant shipment: {awb}")
        print(get_shipment(awb))
