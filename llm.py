import re
from openai import OpenAI
from config import API_KEY, BASE_URL, MODEL, TEMPERATURE

_client = OpenAI(base_url=BASE_URL, api_key=API_KEY)


def complete(system: str, messages: list[dict], max_tokens: int = 3000) -> str:
    response = _client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "system", "content": system}] + messages,
        max_tokens=max_tokens,
        temperature=TEMPERATURE,
    )
    text = response.choices[0].message.content or ""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)  # reasoning models
    return text.strip()
