from typing import List


def detect_scripts(text: str) -> List[str]:
    """
    Identify Unicode scripts present in extracted text.
    Supports Latin, Devanagari, Tamil, Arabic, and CJK detection.
    """
    scripts: set[str] = set()
    for ch in text:
        code = ord(ch)
        if (0x0041 <= code <= 0x005A) or (0x0061 <= code <= 0x007A):
            scripts.add("Latin")
        elif 0x0900 <= code <= 0x097F:
            scripts.add("Devanagari")
        elif 0x0B80 <= code <= 0x0BFF:
            scripts.add("Tamil")
        elif 0x0600 <= code <= 0x06FF:
            scripts.add("Arabic")
        elif 0x4E00 <= code <= 0x9FFF:
            scripts.add("CJK")
    return sorted(scripts) if scripts else ["Unknown"]
