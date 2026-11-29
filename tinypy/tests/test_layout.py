import json
from pathlib import Path


LAYOUT = Path(__file__).parents[1] / "layout" / "qwerty.json"


def key_labels(row):
    return [key.get("label", key.get("type")) for key in row["keys"]]


def test_native_pinyin_layers_and_rows():
    with LAYOUT.open(encoding="utf-8") as stream:
        document = json.load(stream)

    layers = {layer["id"]: layer for layer in document["layers"]}
    assert {"default", "shift", "numpad", "symbol"} <= layers.keys()
    assert all(len(layer["rows"]) == 4 for layer in layers.values())

    letters = layers["default"]
    assert key_labels(letters["rows"][3]) == ["123", "中/英", "space", "return"]
    for row in letters["rows"][:3]:
        for key in row["keys"]:
            if key.get("type") == "key":
                assert "subLabel" not in key
                assert "swipeUp" not in key
                assert "longPress" in key

    numbers = layers["numpad"]["rows"]
    assert key_labels(numbers[0]) == list("1234567890")
    assert key_labels(numbers[1]) == ["-", "/", "：", "；", "（", "）", "¥", "@", "“", "”"]
    assert key_labels(numbers[2]) == ["#+=", "。", "，", "、", "？", "！", ".", "backspace"]
    assert key_labels(numbers[3]) == ["拼音", "space", "return"]

    symbols = layers["symbol"]["rows"]
    assert key_labels(symbols[0]) == ["【", "】", "{", "}", "#", "%", "^", "*", "+", "="]
    assert key_labels(symbols[1]) == ["_", "—", "\\", "|", "~", "《", "》", "$", "&", "·"]
    assert key_labels(symbols[2]) == ["123", "…", "，", "^_^", "？", "！", "’", "backspace"]
    assert key_labels(symbols[3]) == ["拼音", "space", "return"]


if __name__ == "__main__":
    test_native_pinyin_layers_and_rows()
    print("layout checks passed")
