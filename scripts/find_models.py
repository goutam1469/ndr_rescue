import os
from google import genai
from dotenv import load_dotenv

load_dotenv()

# Initialize the client
client = genai.Client(api_key = os.getenv("GEMINI_API_KEY"))

for model in client.models.list():
  print(f"ID: {model.name} | Display Name: {model.display_name}")