"""Operator journal for paired baseline and AI replay results."""

from indian_equity_ai.swing.contracts import BookReplay, ReplayResult


def _money(paise: int) -> str:
    return f"{paise / 100:,.2f}"


def _book_section(book: BookReplay) -> list[str]:
    lines = [
        f"## {book.book.title()} book",
        "",
        "| Session | Cash (INR) | Unsettled (INR) | Positions | NAV (INR) | Events | Blockers |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for transition in book.transitions:
        unsettled = sum(item.amount_paise for item in transition.state.receivables)
        lines.append(
            f"| {transition.state.session} | {_money(transition.state.available_cash_paise)} | "
            f"{_money(unsettled)} | {len(transition.state.positions)} | "
            f"{'N/A' if transition.nav_paise is None else _money(transition.nav_paise)} | "
            f"{len(transition.events)} | {', '.join(transition.blockers) or 'none'} |"
        )
    lines.extend(["", "### Next-session attempts", ""])
    for session, intents in book.decision_intents.items():
        if intents:
            lines.extend(
                f"- `{session}`: {intent.side.upper()} {intent.quantity} "
                f"{intent.identity.symbol} at the next verified open "
                f"because `{intent.decision_id}`."
                for intent in intents
            )
        else:
            lines.append(f"- `{session}`: no new entry intent.")
        if book.risk_vetoes[session]:
            lines.extend(
                f"  - Risk veto: {reason}" for reason in book.risk_vetoes[session]
            )
    lines.extend(["", "### Held positions at replay end", ""])
    if book.final_state.positions:
        for position in book.final_state.positions:
            lines.append(
                f"- `{position.lot_id}`: {position.quantity} {position.identity.symbol}; "
                f"entered `{position.entry_session}`, due `{position.due_session}`, "
                f"decision `{position.decision_id}`."
            )
    else:
        lines.append("No positions remain.")
    return lines


def render_replay_report(result: ReplayResult) -> str:
    lines = [
        "# Swing Daily Replay Journal",
        "",
        f"**Status:** `{result.run_status}`  ",
        f"**Protocol:** `{result.protocol_id}`  ",
        f"**Sessions:** `{result.sessions[0]}` through `{result.sessions[-1]}`  ",
        f"**State chain:** `{result.state_hashes['chain']}`",
        "",
        (
            "> AI and baseline books share the same shortlist and execution engine; "
            "the AI book applies recorded rejections. Modeled fills are not real trades."
        ),
        "",
    ]
    lines.extend(_book_section(result.baseline))
    lines.extend([""])
    lines.extend(_book_section(result.ai))
    lines.extend([""])
    lines.extend(_book_section(result.matched_ai))
    lines.extend([
        "",
        "## Operator questions",
        "",
        (
            "- **Why this trade?** Follow each decision ID through the session's risk "
            "veto and next-session attempt."
        ),
        (
            "- **What changed since yesterday?** Compare cash, unsettled proceeds, "
            "positions, marks, fills, non-fills and blockers by session."
        ),
        "",
        "> No performance, fill quality, or incremental-value claim is made by this replay.",
        "",
    ])
    return "\n".join(lines)
