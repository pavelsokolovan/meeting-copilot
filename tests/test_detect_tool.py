from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_sentence_cli_merges_timed_finals_without_stt(tmp_path):
    sentences = tmp_path / "sentences.txt"
    sentences.write_text(
        "10.0-11.5|Tell me about\n"
        "12.5-14.0|your experience with Python\n"
        "20.0-21.0|Our team is based in Warsaw\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "detect_questions.py"),
            "--sentences",
            str(sentences),
            "--language",
            "en",
            "--show-skipped",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "(en, keyword, turn 1) Tell me about your experience with Python" in result.stdout
    assert "- [20.00–21.00] (THEM) Our team is based in Warsaw" in result.stdout
