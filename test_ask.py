"""Local test - notebooklm login ke baad chalao: python test_ask.py"""
import asyncio
from notebooklm import NotebookLMClient

NOTEBOOK_ID = "df326868-f8a1-4ff3-9c4d-df537c70bc91"

async def main():
    async with NotebookLMClient.from_storage() as client:
        result = await client.chat.ask(
            NOTEBOOK_ID, "How did Ashoka start vegetarianism in India?"
        )
        print("ANSWER:", getattr(result, "answer", result))

asyncio.run(main())
