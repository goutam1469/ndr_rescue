import os
import json
from dotenv import load_dotenv

from gateway.tms_gateway import TMSGateway

load_dotenv()

gateway = TMSGateway(
    api_key = os.getenv("TMS_API_KEY")
)

try:
    #Test 1 : fetch ndr records
    print("Fetching NDRs...")

    ndr = gateway.get_ndr()

    print(json.dumps(
        ndr,
        indent = 2,
        ensure_ascii= False
    ))

    #Test 2: Check Pincode
    print("\nChecking pincode...")

    result = gateway.check_pincode("560001")

    print(json.dumps(
        result,
        indent = 2,
        ensure_ascii = False
    ))

finally:
    gateway.close()