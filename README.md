# Feed Control

An offline study of manual and natural-language controls for a short-video feed. Both interfaces use the same KuaiRec data and ranking model. Preview changes before applying them; Undo restores the previous feed.

## Try the app

[Download the source ZIP](https://github.com/vibhormalik95-hue/FP/archive/refs/heads/main.zip) and follow the [setup guide](docs/TRY-THE-APP.md). Manual controls need no account. To try a written request, use your own Anthropic or OpenAI API key in Model setup.

## Research

- [Paper](paper/COMP9500-Paper.pdf), [presentation](paper/COMP9500-Presentation.pptx), and [contribution record](paper/COMP9500-Contribution-Record.pdf)
- [Code walkthrough](docs/WALKTHROUGH.md)
- [Reproduction guide](docs/REPRODUCE.md) and [third-party notices](NOTICE.md)

## Verify the paper's results

Run these commands from the project folder to check the paper's recorded results:

    python scripts/verify_frozen.py
    python evidence/opus-comparison/recompute.py
    python evidence/opus-comparison/category_shares.py
    python evidence/opus-parser/verify.py
    python evidence/opus-heldout/verify.py
