from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_keyboard_answers_the_full_access_probe_again_when_the_answer_was_lost() -> None:
    """Lifecycle job of e2e 46965059468: TinyPY was up, the check sheet's field still held
    only the probe text and the sheet stayed open, because one lost answer was never repeated."""
    keyboard = (ROOT / "keyboard" / "KeyboardViewController.swift").read_text(encoding="utf-8")
    answer = keyboard[keyboard.index("private func answerFullAccessProbe") :]
    answer = answer[: answer.index("override func viewWillAppear")]

    assert "guard textBefore == tinyPYFullAccessMagicText" in answer
    assert "timeIntervalSince(fullAccessProbeAnsweredAt) > 1" in answer
    assert answer.count("textDocumentProxy.insertText(") == 1
