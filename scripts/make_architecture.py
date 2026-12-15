#!/usr/bin/env python3
"""Draw the architecture diagram (docs/architecture.png + .svg)."""

from __future__ import annotations

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

# Korean glyphs: register a Noto Sans KR face if one is installed.
for candidate in ("/workspace/.fonts/NotoSansKR-400.ttf",
                  "/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Regular.ttf",
                  "/workspace/.fonts/NotoSansKR-500.ttf"):
    if Path(candidate).exists():
        font_manager.fontManager.addfont(candidate)
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=candidate).get_name()
        break
plt.rcParams["axes.unicode_minus"] = False

ROOT = Path(__file__).resolve().parent.parent
BG = "#0b1020"
PANEL = "#141b33"
LINE = "#2a3560"
TXT = "#e8ecf8"
MUTED = "#98a3c7"
ACCENT = "#5ad1a5"
ACCENT2 = "#7aa2ff"
WARN = "#ffb86b"


def box(ax, x, y, w, h, title, lines, color=PANEL, edge=LINE, title_color=TXT):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.12",
                                linewidth=1.4, edgecolor=edge, facecolor=color, zorder=2))
    ax.text(x + w / 2, y + h - 0.28, title, ha="center", va="top", color=title_color,
            fontsize=11.5, fontweight="bold", zorder=3)
    for i, line in enumerate(lines):
        ax.text(x + w / 2, y + h - 0.62 - i * 0.30, line, ha="center", va="top",
                color=MUTED, fontsize=8.8, zorder=3)


def arrow(ax, p1, p2, label=None, color=ACCENT2, style="->", rad=0.0, ls="-"):
    ax.add_patch(FancyArrowPatch(p1, p2, arrowstyle=style, mutation_scale=13,
                                 linewidth=1.4, color=color, zorder=1,
                                 connectionstyle=f"arc3,rad={rad}", linestyle=ls))
    if label:
        ax.text((p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2 + 0.12, label, ha="center",
                va="bottom", color=color, fontsize=8.2, zorder=4)


def main() -> None:
    fig, ax = plt.subplots(figsize=(13.6, 7.4), dpi=170)
    fig.patch.set_facecolor(BG)
    ax.set_facecolor(BG)
    ax.set_xlim(0, 14)
    ax.set_ylim(0, 7.6)
    ax.axis("off")

    ax.text(0.35, 7.2, "통화 감독관 · Voice AML Desk — Twilio ConversationRelay + grounded Korean AML rules",
            color=TXT, fontsize=13.5, fontweight="bold")
    ax.text(0.35, 6.86, "계산은 코드, 말은 모델, 근거는 조문, 개인정보는 0바이트",
            color=MUTED, fontsize=9.5)

    # caller
    box(ax, 0.35, 4.9, 1.95, 1.5, "Caller", ["지점·준법 담당자", "전화 한 통", "(PSTN / VoIP)"],
        edge=ACCENT)
    # twilio
    box(ax, 2.85, 4.55, 2.2, 2.1, "Twilio Voice", ["ConversationRelay", "STT · TTS · turn-taking",
                                                   "barge-in · DTMF"],
        edge=ACCENT2)
    # our server
    box(ax, 6.25, 3.05, 2.35, 4.0, "FastAPI service", [
        "/twiml → TwiML", "/ws  protocol.py", "session.py", "reconnect · interrupt",
        "silence · DTMF", "/simulator · /api/call", "/stats (PII-free)"],
        color="#101a36")
    # privacy
    box(ax, 8.85, 4.55, 2.3, 1.9, "privacy.py", ["마스킹 (주민·계좌·카드", "전화·이메일·이름·주소)",
                                                "outbound leak guard"], edge=WARN)
    # agent
    box(ax, 8.85, 2.35, 2.3, 1.95, "agent.py", ["intent · slot filling", "verdict → 문장",
                                               "DTMF 메뉴 · 기권"], edge=ACCENT)
    # rules
    box(ax, 11.55, 4.55, 2.1, 1.9, "rules.py", ["CTR · STR · CDD · EDD", "가상자산 · 외환 · 지급정지",
                                               "결정론, 재현 가능"], edge=ACCENT)
    # index
    box(ax, 11.55, 2.35, 2.1, 1.9, "retrieval.py", ["BM25 (한글 n-gram)", "7개 법령 · 45개 조문",
                                                   "임계 미달 → 기권"], edge=ACCENT2)
    # llm
    box(ax, 9.05, 0.75, 1.9, 1.15, "LLM (선택)", ["표현만 다듬음", "인용 검증 실패 → 폐기"],
        edge=MUTED)
    # data
    box(ax, 11.55, 0.75, 2.1, 1.15, "data/", ["kofiu_legal_db.json", "국가법령정보센터 원문"], edge=MUTED)
    # browser sim
    box(ax, 6.25, 1.35, 2.35, 1.2, "Browser simulator", ["/simulator (Web Speech)", "번호 없이 시연·녹화"], edge=ACCENT2)

    # arrows
    arrow(ax, (2.3, 5.65), (2.85, 5.65), "음성", color=ACCENT)
    arrow(ax, (5.05, 6.05), (6.25, 6.05), color=ACCENT2)
    ax.text(5.65, 6.18, "wss JSON", ha="center", va="bottom", color=ACCENT2, fontsize=8)
    arrow(ax, (6.25, 5.15), (5.05, 5.15), color=ACCENT2)
    ax.text(5.65, 5.3, "tokens · DTMF", ha="center", va="bottom", color=ACCENT2, fontsize=8)
    arrow(ax, (8.6, 5.1), (8.85, 5.1))
    arrow(ax, (8.85, 3.3), (8.6, 3.3), style="->", color=WARN)
    arrow(ax, (11.15, 5.5), (11.55, 5.5))
    arrow(ax, (11.15, 2.8), (11.55, 2.8))
    arrow(ax, (11.55, 1.32), (11.15, 1.55), style="->", color=MUTED, ls="--")
    arrow(ax, (10.0, 2.35), (10.0, 1.9), style="<->", color=MUTED, ls="--")
    # browser simulator talks to the same service
    arrow(ax, (7.4, 2.55), (7.4, 3.05), style="<->", color=ACCENT2, ls="--")
    ax.text(7.55, 2.78, "/simulator/ws", ha="left", va="center", color=ACCENT2, fontsize=7.8)

    ax.text(0.35, 0.42, "개인정보는 마스킹된 문장만 규칙 엔진·검색·모델로 들어가고, 원문은 통화 종료 시 메모리에서 사라집니다.",
            color=MUTED, fontsize=9)
    ax.text(0.35, 0.14, "실패한 통화도 근거 없는 조문은 말하지 않습니다 — 임계 미달이면 기권합니다.",
            color="#6f7ba3", fontsize=8.6)

    out_png = ROOT / "docs" / "architecture.png"
    out_svg = ROOT / "docs" / "architecture.svg"
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, facecolor=BG, bbox_inches="tight")
    fig.savefig(out_svg, facecolor=BG, bbox_inches="tight")
    print("wrote", out_png, out_svg)


if __name__ == "__main__":
    main()
