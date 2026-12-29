"""The page to look through before apply."""

import html
from pathlib import Path

from decks.language.audio.audio_helpers import sound_names
from decks.language.language_consts import STAGED_MEDIA_DIR
from decks.language.language_types import Plan, PlanItem

_PAGE = """<!doctype html>
<meta charset="utf-8">
<title>{title}</title>
<style>
body {{ font-family: sans-serif; margin: 2em; }}
table {{ border-collapse: collapse; }}
td, th {{ border: 1px solid #999; padding: .4em; vertical-align: top; }}
code {{ white-space: pre-wrap; }}
</style>
<h1>{title}</h1>
<p>{planned} planned, {skipped} skipped. Run <code>{run}</code>.</p>
<table>
<tr><th>Note</th><th>Action</th><th>Back before</th><th>Back after</th><th>Audio</th></tr>
{items}
</table>
<h2>Skipped</h2>
<table>
<tr><th>Note</th><th>Reason</th></tr>
{skips}
</table>
"""


def _players(item: PlanItem, media_dir: Path) -> str:
    staged = {media.filename for media in item.media}
    new = set(sound_names(item.after["Back"])) - set(sound_names(item.before["Back"]))
    sources = [
        f"{STAGED_MEDIA_DIR}/{name}" if name in staged else (media_dir / name).as_uri()
        for name in sorted(new)
    ]
    return "".join(
        f'<audio controls preload="none" src="{html.escape(source)}"></audio>'
        for source in sources
    )


def _row(cells: list[str]) -> str:
    return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"


def render_report(plan: Plan, run: str, media_dir: Path) -> str:
    """`media_dir` is Anki's media folder, for clips it already holds."""
    items = "\n".join(
        _row(
            [
                str(item.note_id),
                html.escape(item.action)
                + ("" if item.approved else " (needs --approve)"),
                f"<code>{html.escape(item.before['Back'])}</code>",
                f"<code>{html.escape(item.after['Back'])}</code>",
                _players(item, media_dir),
            ]
        )
        for item in plan.items
    )
    skips = "\n".join(
        _row([str(skip.note_id), html.escape(skip.reason)]) for skip in plan.skipped
    )
    return _PAGE.format(
        title=html.escape(f"{plan.deck}: {plan.need.name.lower()}"),
        planned=len(plan.items),
        skipped=len(plan.skipped),
        run=html.escape(run),
        items=items,
        skips=skips,
    )
