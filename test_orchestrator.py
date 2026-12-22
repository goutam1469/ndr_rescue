from agents.orchestrator import handle_message

conversation = {
    "awb": "ABC123",
    "date": None,
    "slot": None,
    "pending": None,
    "messages": []
}

print("Delivery Support Bot")
print("Type 'exit' to quit.\n")

while True:

    message = input("You: ")

    if message.lower() == "exit":
        break

    result = handle_message(conversation, message)

    print("\nBot:", result["reply"])
    print("Action:", result["action"])
    print("Payload:", result["payload"])
    print("State:", conversation)
    print()