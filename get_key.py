import requests

BASE_URL = "https://d2fx6o52qv8n2b.cloudfront.net"

response = requests.post(
    f"{BASE_URL}/v1/sandbox/tenants",
    json={"name": "goutam"},
    timeout=10
)

print(response.status_code)
print(response.text)