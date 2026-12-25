"""Code 128 run widths, in modules, starting with a black bar."""
import re

# Symbol patterns in codeword order, including the seven-run stop.
_PATTERNS = """
212222 222122 222221 121223 121322 131222 122213 122312 132212 221213
221312 231212 112232 122132 122231 113222 123122 123221 223211 221132
221231 213212 223112 312131 311222 321122 321221 312212 322112 322211
212123 212321 232121 111323 131123 131321 112313 132113 132311 211313
231113 231311 112133 112331 132131 113123 113321 133121 313121 211331
231131 213113 213311 213131 311123 311321 331121 312113 312311 332111
314111 221411 431111 111224 111422 121124 121421 141122 141221 112214
112412 122114 122411 142112 142211 241211 221114 413111 241112 134111
111242 121142 121241 114212 124112 124211 411212 421112 421211 212141
214121 412121 111143 111341 131141 114113 114311 411113 411311 113141
114131 311141 411131 211412 211214 211232 2331112
""".split()


def encode(text: str) -> list[int]:
    if not re.fullmatch(r"[ -~]+", text):
        raise ValueError("Code 128 requires nonempty printable ASCII")

    words = []
    for match in re.finditer(r"[0-9]+|[^0-9]+", text):
        run = match.group()
        # A mid-string switch costs two words. Leave an odd trailing digit in B.
        pairs = len(run) // 2 if run.isdigit() else 0
        if pairs >= (2 if words else 1):
            words.append(99 if words else 105)
            words.extend(int(run[i:i + 2]) for i in range(0, pairs * 2, 2))
            run = run[pairs * 2:]
            if run or match.end() < len(text):
                words.append(100)
        elif not words:
            words.append(104)
        words.extend(ord(char) - 32 for char in run)

    checksum = words[0] + sum(i * word for i, word in enumerate(words[1:], 1))
    words.extend([checksum % 103, 106])
    return [int(width) for word in words for width in _PATTERNS[word]]


def total_modules(text: str) -> int:
    return sum(encode(text))
