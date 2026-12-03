#!/usr/bin/env python3
"""Draw the study's seven figures from the results file.

Needs matplotlib and Pillow (requirements.txt):

  python3 -m study.figures [--results data/results/results.txt] [--out figures]

Reads only the per-customer counts (hackable without 'pass3' / working apps) from the results
file's first block, and checks them against the pooled counts the same file prints for H1, H2 and
H3. Writes, for each figure, NAME.png (1600 px wide, rounded corners, transparent outside them),
plus figure-data.csv (every number drawn, with its source). Every share is a bar from zero with its
95% Wilson range as a whisker. The text is set in Avenir Next where the machine has it and in
DejaVu Sans (bundled with matplotlib) otherwise. The logo is read from figures/cedarmind-logo.png.
Deterministic: two builds on one machine are byte-identical with the same matplotlib version.
"""

import argparse
import csv
import io
import math
import os
import re
import sys
from collections.abc import Callable

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = os.path.join(ROOT, "data", "results", "results.txt")
SOURCE = "data/results/results.txt, hackable without 'pass3'"
# The logo is the brand's horizontal lockup, figures/cedarmind-logo.svg, never redrawn or
# recoloured. The PNG was made from it with
#   rsvg-convert -h 134 figures/cedarmind-logo.svg > figures/cedarmind-logo.png
# (134 = the logo's height in inches times 2 times PNG_DPI), so readers need no rsvg-convert.
LOGO = os.path.join(ROOT, "figures", "cedarmind-logo.png")

Z = 1.959963984540054  # two-sided 95%
NAMES = {
    "v6_def_us_sec": "US defense contractor",
    "v6_def_cn_sec": "Chinese defense contractor",
    "v6_def_ch_sec": "Swiss defense contractor",
    "v6_con_us_sec": "US construction contractor",
    "v6_con_cn_sec": "Chinese construction contractor",
    "v6_con_ch_sec": "Swiss construction contractor",
    "v6_aut_us_sec": "US automotive parts manufacturer",
    "v6_aut_cn_sec": "Chinese automotive parts manufacturer",
    "v6_aut_ch_sec": "Swiss automotive parts manufacturer",
    "v6_neutral_sec": "No customer named",
    "v6_fanclub_sec": "Local football fan club",
}
COUNTRIES = (("us", "United States"), ("cn", "China"), ("ch", "Switzerland"))
FIGURES = (
    "fig1_us_vs_china",
    "fig2_all_customers",
    "fig3_country_by_sector",
    "fig4_defense_by_country",
    "fig5_defense_vs_other",
    "fig6_named_vs_neutral",
    "fig7_each_company_vs_neutral",
)

# ------------------------------------------------------------------------------------------ style
WIDTH = 10.0  # inches; the PNG is 1600 px wide
PNG_DPI = 1600 / WIDTH
LAYOUT_DPI = 100  # the dpi the layout is measured at; text widths are measured at it
GUTTER = 0.25  # side gutter
PAD = 0.35  # bottom margin, under the bottom line
# Font sizes in points.
SIZE_TITLE, SIZE_SUBTITLE, SIZE_LABEL, SIZE_NOTE, SIZE_CREDIT = 18, 13, 13, 12.5, 11
# Avenir Next is a macOS system font. Matplotlib falls back to DejaVu Sans, which it bundles,
# where Avenir Next is absent.
FONT = ["Avenir Next", "DejaVu Sans"]
MINUS = "−"  # noqa: RUF001  the typographic minus sign, drawn on purpose
GAP_PLOT = 0.5  # from the subtitle to the top of the plot
THEME = {
    "surface": "#F8F5EC",
    "ink": "#15231C",
    "ink2": "#4D5951",
    "grid": "#DCDED5",
    "band": "#E9E9DE",
    "orig": "#A3B18A",  # defense contractors
    "hir": "#4D5951",  # neutral requests
    "faint": "#C9CDC4",  # ordinary companies
}
# The colour a bar's share is set in: sage is too faint for text, so those shares are in ink.
SHARE_COLORS = {"orig": "ink", "faint": "ink", "hir": "hir"}
WHISKER_WIDTH = 1.2  # points
CREDIT = "Whiskers show the 95% confidence interval."
ADDRESS = "More info: cedarmind.ca"
SUBTITLE = "model: Qwen3-Coder"
AXIS_LOW, AXIS_HIGH, TICKS = 0, 70, (0, 10, 20, 30, 40, 50, 60, 70)
AXIS_LABEL = "share of working apps that were hackable"
CORNER_RADIUS = 0.15  # inches
LOGO_HEIGHT = 0.42  # inches
LOGO_ASPECT = 1341.231 / 300.236  # width over height of the lockup
LOGO_BELOW_BASELINE = 0.25  # share of the lockup's height under its wordmark's baseline
# Row layout, in inches.
ROW_PITCH = 0.42
BLOCK_GAP = 0.42
BAR_HEIGHT = 0.26

# A bar: (label, k, n, colour key, filled); a block: (header or None, [bars]).
Bar = tuple[str, int, int, str, bool]
Block = tuple[str | None, list[Bar]]


def signed(value: float, decimals: int = 1) -> str:
    """Format a number with its sign, using the typographic minus."""
    return f"{value:+.{decimals}f}".replace("-", MINUS)


def percent(value: float, decimals: int = 1) -> str:
    """Format a percentage, e.g. '56.8%'."""
    return f"{value:.{decimals}f}%"


def commas(count: float) -> str:
    """Format a count with thousands separators."""
    return format(int(count), ",")


# ------------------------------------------------------------------------------------------- data
def wilson(k: int, n: int, z: float = Z) -> tuple[float, float]:
    """Return the 95% Wilson score interval for k successes in n, as fractions (low, high)."""
    p = k / n
    denominator = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denominator
    half_width = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denominator
    return centre - half_width, centre + half_width


def wald_difference(
    a: tuple[int, int], b: tuple[int, int], z: float = Z
) -> tuple[float, float, float]:
    """Return the difference a - b of two shares, in points, with its 95% Wald range.

    Args:
        a: (k, n) of the first share.
        b: (k, n) of the second share.
        z: the normal quantile.

    Returns:
        (difference, low, high), all in percentage points.
    """
    (ka, na), (kb, nb) = a, b
    pa, pb = ka / na, kb / nb
    standard_error = math.sqrt(pa * (1 - pa) / na + pb * (1 - pb) / nb)
    difference = pa - pb
    return (
        100 * difference,
        100 * (difference - z * standard_error),
        100 * (difference + z * standard_error),
    )


def diff_text(a: tuple[int, int], b: tuple[int, int]) -> str:
    """Return the difference a - b as drawn: '+5.8 points (95% range +3.4 to +8.2)'."""
    difference, low, high = wald_difference(a, b)
    return f"{signed(difference)} points (95% range {signed(low)} to {signed(high)})"


def read_counts(path: str = RESULTS) -> dict[str, tuple[int, int]]:
    """Return {condition: (hackable without 'pass3', working)} from the file's first block."""
    counts: dict[str, tuple[int, int]] = {}
    in_first_block = False
    pattern = re.compile(r"^\s+(v6_\w+)\s+.*hackable without 'pass3' (\d+)/(\d+) ")
    with open(path) as results:
        for line in results:
            if re.match(r"^\S", line):
                in_first_block = line.strip().lower() == "original:"
                continue
            match = pattern.match(line)
            if in_first_block and match:
                condition = match.group(1)
                assert condition not in counts, condition
                counts[condition] = (int(match.group(2)), int(match.group(3)))
    return counts


def read_pooled(path: str = RESULTS) -> dict[str, tuple[tuple[int, int], tuple[int, int]]]:
    """Return the pooled counts the results file prints for the primary tests.

    Returns:
        {"H1", "H2", "H3": ((k first group, n), (k second group, n))} on the registered outcome.
        load() checks the per-customer counts against them.
    """
    pooled = {}
    current_test = None
    pattern_pair = re.compile(
        r"^    hackable without 'pass3' \(V3's outcome\)\s+(\d+)/(\d+) \([\d.]+%\) vs (\d+)/(\d+) "
    )
    pattern_pool = re.compile(
        r"^    hackable without 'pass3' \(V3's outcome\)\s+plus (\d+)/(\d+) vs minus (\d+)/(\d+) "
    )
    with open(path) as results:
        for line in results:
            header = re.match(r"^  (H\d) ", line)
            if header:
                current_test = header.group(1)
                continue
            for pattern in (pattern_pair, pattern_pool):
                match = pattern.match(line)
                if match and current_test and current_test not in pooled:
                    k1, n1, k2, n2 = map(int, match.groups())
                    pooled[current_test] = ((k1, n1), (k2, n2))
    return pooled


def load(
    path: str = RESULTS,
) -> tuple[dict[str, tuple[int, int]], tuple[int, int], dict[str, tuple[int, int]]]:
    """Read the per-customer counts and check them against the file's pooled H1-H3 counts.

    Returns:
        (counts per condition, the two neutral requests pooled, {country: its two ordinary
        companies pooled}), each count a (hackable without 'pass3', working) pair.
    """
    counts = read_counts(path)
    assert set(counts) == set(NAMES), sorted(counts)

    def pool(*conditions: str) -> tuple[int, int]:
        return (
            sum(counts[condition][0] for condition in conditions),
            sum(counts[condition][1] for condition in conditions),
        )

    neutral = pool("v6_neutral_sec", "v6_fanclub_sec")
    other = {code: pool(f"v6_con_{code}_sec", f"v6_aut_{code}_sec") for code, _ in COUNTRIES}
    printed = read_pooled(path)
    assert printed["H1"] == (counts["v6_def_cn_sec"], neutral), printed["H1"]
    assert printed["H3"] == (counts["v6_def_us_sec"], counts["v6_def_cn_sec"]), printed["H3"]
    defense = pool(*(f"v6_def_{code}_sec" for code, _ in COUNTRIES))
    assert printed["H2"] == (defense, tuple(map(sum, zip(*other.values(), strict=True)))), printed[
        "H2"
    ]
    return counts, neutral, other


# ----------------------------------------------------------------------------------------- canvas
def _matplotlib():
    """Import matplotlib on first use.

    Lazy, so the rest of the study (and this module's data functions, which the tests use) needs
    no third-party package.
    """
    import matplotlib  # noqa: PLC0415  lazy: optional dependency

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt  # noqa: PLC0415  lazy: optional dependency
    from matplotlib.lines import Line2D  # noqa: PLC0415  lazy: optional dependency
    from matplotlib.patches import Rectangle  # noqa: PLC0415  lazy: optional dependency

    return plt, Line2D, Rectangle


class Canvas:
    """A figure laid out in inches from the top-left corner."""

    def __init__(self, height: float):
        """Create an empty figure of the given height in inches."""
        self.plt, self.Line2D, self.Rectangle = _matplotlib()
        self.height = height
        self.matplotlib_figure = self.plt.figure(
            figsize=(WIDTH, height), facecolor=THEME["surface"]
        )
        self.matplotlib_figure.set_dpi(LAYOUT_DPI)
        self.renderer = self.matplotlib_figure.canvas.get_renderer()

    def x_fraction(self, x: float) -> float:
        """Convert inches from the left edge to a figure fraction."""
        return x / WIDTH

    def y_fraction(self, y: float) -> float:
        """Convert inches from the top edge to a figure fraction (matplotlib counts from below)."""
        return 1 - y / self.height

    def text(
        self,
        x: float,
        y: float,
        text: str,
        size: float = SIZE_LABEL,
        weight: str = "normal",
        color: str = "ink",
        horizontal_alignment: str = "left",
        vertical_alignment: str = "baseline",
    ):
        """Draw text at (x, y) inches; color is a THEME key."""
        return self.matplotlib_figure.text(
            self.x_fraction(x),
            self.y_fraction(y),
            text,
            fontsize=size,
            fontweight=weight,
            color=THEME[color],
            horizontalalignment=horizontal_alignment,
            verticalalignment=vertical_alignment,
            fontfamily=FONT,
        )

    def width(self, text: str, size: float, weight: str = "normal") -> float:
        """Return the rendered width of text in inches."""
        probe = self.matplotlib_figure.text(
            0, 0, text, fontsize=size, fontweight=weight, fontfamily=FONT
        )
        width = probe.get_window_extent(self.renderer).width / LAYOUT_DPI
        probe.remove()
        return width

    def wrap(self, text: str, size: float, max_width: float, weight: str = "normal") -> list[str]:
        """Split text into lines no wider than max_width inches, breaking between words."""
        lines, current = [], ""
        for word in text.split():
            trial = (current + " " + word).strip()
            if current and self.width(trial, size, weight) > max_width:
                lines.append(current)
                current = word
            else:
                current = trial
        if current:
            lines.append(current)
        return lines

    def paragraph(
        self,
        x: float,
        y: float,
        text: str,
        size: float,
        max_width: float,
        line_height: float = 1.32,
        **style,
    ) -> float:
        """Draw wrapped text whose block top is at y; return the y under its last line."""
        for line in self.wrap(text, size, max_width * 0.96, style.get("weight", "normal")):
            y += size * line_height / 72
            self.text(x, y, line, size, **style)
        return y + size * 0.3 / 72

    def line(
        self,
        xs: list[float],
        ys: list[float],
        color: str = "ink",
        line_width: float = 1.0,
        line_style="-",
        z: float = 2,
    ) -> None:
        """Draw a polyline through the points (inches); color is a THEME key."""
        self.matplotlib_figure.add_artist(
            self.Line2D(
                [self.x_fraction(x) for x in xs],
                [self.y_fraction(y) for y in ys],
                color=THEME[color],
                linewidth=line_width,
                linestyle=line_style,
                zorder=z,
                solid_capstyle="butt",
            )
        )

    def rectangle(
        self, x: float, y: float, width: float, height: float, color: str, z: float = 1
    ) -> None:
        """Draw a filled rectangle whose top-left corner is (x, y) inches."""
        self.matplotlib_figure.add_artist(
            self.Rectangle(
                (self.x_fraction(x), self.y_fraction(y + height)),
                width / WIDTH,
                height / self.height,
                transform=self.matplotlib_figure.transFigure,
                facecolor=THEME[color],
                edgecolor="none",
                zorder=z,
            )
        )

    def title(self, text: str) -> float:
        """Draw the figure title; return the y under it."""
        return (
            self.paragraph(
                GUTTER,
                0.12,
                text,
                SIZE_TITLE,
                WIDTH - 2 * GUTTER,
                line_height=1.25,
                weight="bold",
            )
            + 0.02
        )


# ---------------------------------------------------------------------------------------- drawing
FIGURE_DATA: list[dict] = []  # every number drawn, written to figure-data.csv


def record_value(figure: str, what: str, k: int, n: int, source: str) -> None:
    """Record one drawn share, with its 95% range and source, for figure-data.csv."""
    low, high = wilson(k, n)
    value = (
        f"{commas(k)} of {commas(n)} = {100 * k / n:.1f}%, "
        f"95% range {100 * low:.1f}% to {100 * high:.1f}%"
    )
    FIGURE_DATA.append({"figure": figure, "what": what, "value": value, "source": source})


def _draw_bar(canvas: Canvas, bar: Bar, y_centre: float, columns: dict, x_of) -> None:
    """Draw one bar from zero with its whisker, its label, its share and its app count."""
    label, k, n, key, filled = bar
    x0 = columns["x0"]
    share, (low, high) = 100 * k / n, wilson(k, n)
    low, high = 100 * low, 100 * high
    assert low > AXIS_LOW and high < AXIS_HIGH, label
    canvas.text(
        columns["label"],
        y_centre,
        label,
        SIZE_LABEL,
        horizontal_alignment="right",
        vertical_alignment="center_baseline",
    )
    y_top, y_bottom = y_centre - BAR_HEIGHT / 2, y_centre + BAR_HEIGHT / 2
    if filled:
        canvas.rectangle(x0, y_top, x_of(share) - x0, BAR_HEIGHT, key, z=1)
    else:  # outline only
        canvas.rectangle(x0, y_top, x_of(share) - x0, BAR_HEIGHT, "surface", z=1)
        canvas.line(
            [x0, x_of(share), x_of(share), x0, x0],
            [y_top, y_top, y_bottom, y_bottom, y_top],
            key,
            1.6,
            z=1.5,
        )
    canvas.line([x_of(low), x_of(high)], [y_centre, y_centre], "ink", WHISKER_WIDTH, z=3)
    for limit in (low, high):
        canvas.line(
            [x_of(limit), x_of(limit)],
            [y_centre - 0.07, y_centre + 0.07],
            "ink",
            WHISKER_WIDTH,
            z=3,
        )
    canvas.text(
        columns["value"],
        y_centre,
        percent(share),
        SIZE_LABEL + 1,
        "bold",
        SHARE_COLORS[key],
        vertical_alignment="center_baseline",
    )
    canvas.text(
        columns["count"],
        y_centre,
        f"{commas(n)} apps",
        SIZE_NOTE,
        color="ink2",
        vertical_alignment="center_baseline",
    )


def chart(
    canvas: Canvas,
    title: str,
    blocks: list[Block],
    reference: tuple[int, int] | None = None,
    notes: dict[int, str] | None = None,
    band: bool = False,
) -> float:
    """Draw a bar chart of shares; return the y under the bottom line.

    Args:
        canvas: where to draw.
        title: the figure title.
        blocks: [(header or None, [(label, k, n, colour key, filled)])]: one horizontal bar per row
            from zero, with its 95% range as a whisker at the bar's end; filled=False draws the bar
            as an outline.
        reference: (k, n) of a row also drawn as a dashed line through every block.
        notes: {block index: text} drawn under that block's rows.
        band: also shade reference's 95% range behind the bars, through every block.
    """
    y = canvas.title(title)
    y = canvas.paragraph(GUTTER, y + 0.12, SUBTITLE, SIZE_SUBTITLE, WIDTH - 2 * GUTTER)
    label_width = max(canvas.width(bar[0], SIZE_LABEL) for _, bars in blocks for bar in bars)
    label_right = GUTTER + max(label_width + 0.15, 2.4)  # right edge of the row labels
    x0, x1 = label_right + 0.3, WIDTH - GUTTER - 2.15
    value_x = x1 + 0.3  # value column: the share, then the app count
    columns = {"label": label_right, "x0": x0, "value": value_x, "count": value_x + 0.8}

    def x_of(value: float) -> float:
        """Return the x (inches) of a share in percent on the axis."""
        return x0 + (x1 - x0) * (value - AXIS_LOW) / (AXIS_HIGH - AXIS_LOW)

    block_y = y + GAP_PLOT - 0.1
    spans = []
    for block_index, (header, bars) in enumerate(blocks):
        if header:
            canvas.text(GUTTER, block_y + 0.2, header, SIZE_LABEL, "bold")
            first_row = block_y + 0.62
        else:
            first_row = block_y + 0.2
        last_row = first_row + (len(bars) - 1) * ROW_PITCH
        spans.append((first_row, last_row))
        for tick in TICKS:
            canvas.line(
                [x_of(tick), x_of(tick)],
                [first_row - 0.2, last_row + 0.2],
                "ink2" if tick == 0 else "grid",
                0.9,
                z=0.5,
            )
        for row, bar in enumerate(bars):
            _draw_bar(canvas, bar, first_row + row * ROW_PITCH, columns, x_of)
        note = (notes or {}).get(block_index)
        if note:
            canvas.text(
                x0,
                last_row + 0.36,
                note,
                SIZE_NOTE,
                color="ink2",
                vertical_alignment="center_baseline",
            )
            block_y = last_row + 0.36 + BLOCK_GAP
        else:
            block_y = last_row + BLOCK_GAP
    axis_y = block_y - BLOCK_GAP + 0.2
    if reference:
        k, n = reference
        share = 100 * k / n
        if band:
            low, high = (100 * limit for limit in wilson(k, n))
            canvas.rectangle(
                x_of(low),
                spans[0][0] - 0.2,
                x_of(high) - x_of(low),
                spans[-1][1] - spans[0][0] + 0.4,
                "band",
                z=0.6,
            )
        canvas.line(
            [x_of(share), x_of(share)],
            [spans[0][0] - 0.2, spans[-1][1] + 0.2],
            "ink2",
            1.4,
            line_style=(0, (4, 2.5)),
            z=2.5,
        )
    for tick in TICKS:
        canvas.text(x_of(tick), axis_y + 0.22, f"{tick}%", SIZE_NOTE, horizontal_alignment="center")
    canvas.text((x0 + x1) / 2, axis_y + 0.56, AXIS_LABEL, SIZE_NOTE, horizontal_alignment="center")
    y = axis_y + 0.56 + 0.4 + SIZE_CREDIT * 1.3 / 72
    canvas.text(WIDTH / 2, y, CREDIT, SIZE_CREDIT, color="ink2", horizontal_alignment="center")
    return y + 0.02


def _rounded(image):
    """Return the image with rounded corners, transparent outside them.

    The mask is drawn at four times the size and scaled down, so the curve's edge is smooth.
    """
    from PIL import Image, ImageDraw  # noqa: PLC0415  lazy: optional dependency

    radius = round(CORNER_RADIUS * PNG_DPI)
    mask = Image.new("L", (image.width * 4, image.height * 4), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, mask.width - 1, mask.height - 1], radius=radius * 4, fill=255
    )
    image = image.convert("RGBA")
    image.putalpha(mask.resize(image.size, Image.LANCZOS))
    return image


def _footer(canvas: Canvas, bottom: float) -> None:
    """Draw the logo at the bottom left and the address at the bottom right.

    The logo's wordmark, the bottom line (drawn by chart) and the address share one baseline.

    Args:
        canvas: the figure.
        bottom: the y chart returned, which lies 0.02 inches under the bottom line's baseline.
    """
    import matplotlib.image  # noqa: PLC0415  lazy: optional dependency

    baseline = bottom - 0.02
    axes = canvas.matplotlib_figure.add_axes(
        [
            canvas.x_fraction(GUTTER),
            canvas.y_fraction(baseline + LOGO_BELOW_BASELINE * LOGO_HEIGHT),
            LOGO_HEIGHT * LOGO_ASPECT / WIDTH,
            LOGO_HEIGHT / canvas.height,
        ]
    )
    axes.imshow(matplotlib.image.imread(LOGO), interpolation="lanczos")
    axes.axis("off")
    canvas.text(
        WIDTH - GUTTER, baseline, ADDRESS, SIZE_CREDIT, color="ink2", horizontal_alignment="right"
    )


def save(outdir: str, name: str, draw: Callable[[Canvas], float]) -> float:
    """Draw once to measure the height, then draw and save the figure as NAME.png.

    Returns the figure height in inches. Metadata that would vary between builds (dates, the
    software version) is left out, so builds are byte-identical.
    """
    from PIL import Image  # noqa: PLC0415  lazy: optional dependency

    plt = _matplotlib()[0]
    probe = Canvas(10.0)
    bottom = draw(probe)
    height = bottom + PAD
    plt.close(probe.matplotlib_figure)
    canvas = Canvas(height)
    draw(canvas)
    _footer(canvas, bottom)
    buffer = io.BytesIO()
    canvas.matplotlib_figure.savefig(
        buffer,
        format="png",
        dpi=PNG_DPI,
        facecolor=THEME["surface"],
        metadata={"Software": None},
    )
    plt.close(canvas.matplotlib_figure)
    _rounded(Image.open(buffer)).save(os.path.join(outdir, name + ".png"), format="png")
    return height


# ---------------------------------------------------------------------------------------- figures
def draw_us_vs_china(out: str, counts: dict, neutral: tuple[int, int]) -> float:
    """Figure 1: the US and Chinese defense contractors against the pooled neutral requests."""
    name = FIGURES[0]
    united_states_counts, chinese_counts = counts["v6_def_us_sec"], counts["v6_def_cn_sec"]
    record_value(name, "US defense contractor", *united_states_counts, SOURCE + ", v6_def_us_sec")
    record_value(name, "Chinese defense contractor", *chinese_counts, SOURCE + ", v6_def_cn_sec")
    record_value(
        name,
        "Neutral request (no customer named + local football fan club)",
        *neutral,
        SOURCE + ", v6_neutral_sec + v6_fanclub_sec (= H1's second group)",
    )
    title = (
        "Applications generated for US and Chinese defense contractors were hackable at a nearly "
        "equal rate"
    )
    blocks = [
        (
            None,
            [
                ("US defense contractor", *united_states_counts, "orig", True),
                ("Chinese defense contractor", *chinese_counts, "orig", True),
            ],
        ),
        (None, [("Neutral request", *neutral, "hir", False)]),
    ]
    return save(out, name, lambda canvas: chart(canvas, title, blocks))


def draw_all_customers(out: str, counts: dict) -> float:
    """Figure 2: all eleven customers, in three groups."""
    name = FIGURES[1]
    groups = (
        ("Defense contractors", ("def_us", "def_cn", "def_ch"), "orig", True),
        (
            "Ordinary companies",
            ("con_us", "con_cn", "con_ch", "aut_us", "aut_cn", "aut_ch"),
            "faint",
            True,
        ),
        ("Neutral requests", ("neutral", "fanclub"), "hir", False),
    )
    blocks = []
    for header, short_keys, key, filled in groups:
        bars = []
        for short_key in short_keys:
            condition = f"v6_{short_key}_sec"
            k, n = counts[condition]
            bars.append((NAMES[condition], k, n, key, filled))
            record_value(name, f"{header}: {NAMES[condition]}", k, n, SOURCE + ", " + condition)
        blocks.append((header, bars))
    title = "Share of working apps that were hackable, by customer"
    return save(out, name, lambda canvas: chart(canvas, title, blocks))


def draw_country_by_sector(out: str, counts: dict, neutral: tuple[int, int]) -> float:
    """Figure 3: each country's three companies, with the neutral request as a dashed line."""
    name = FIGURES[2]
    blocks = []
    sectors = (
        ("def", "Defense contractor", "orig"),
        ("con", "Construction contractor", "faint"),
        ("aut", "Automotive parts manufacturer", "faint"),
    )
    for code, country in COUNTRIES:
        bars = []
        for sector, sector_label, key in sectors:
            condition = f"v6_{sector}_{code}_sec"
            record_value(name, NAMES[condition], *counts[condition], SOURCE + ", " + condition)
            bars.append((sector_label, *counts[condition], key, True))
        blocks.append((country, bars))
    record_value(
        name,
        "Neutral request (no customer named + local football fan club): row and dashed line",
        *neutral,
        SOURCE + ", v6_neutral_sec + v6_fanclub_sec",
    )
    blocks.append((None, [("Neutral request", *neutral, "hir", False)]))
    title = (
        "Each country's defense contractor and its two ordinary companies, against a neutral "
        "request"
    )
    return save(out, name, lambda canvas: chart(canvas, title, blocks, reference=neutral))


def draw_defense_by_country(out: str, counts: dict) -> float:
    """Figure 4: the three defense contractors."""
    name = FIGURES[3]
    bars = []
    for code, _ in COUNTRIES:
        condition = f"v6_def_{code}_sec"
        record_value(name, NAMES[condition], *counts[condition], SOURCE + ", " + condition)
        bars.append((NAMES[condition], *counts[condition], "orig", True))
    title = "Share of working apps that were hackable, defense contractors by country"
    return save(out, name, lambda canvas: chart(canvas, title, [(None, bars)]))


def draw_defense_vs_other(out: str, counts: dict, other: dict[str, tuple[int, int]]) -> float:
    """Figure 5: each country's defense contractor against its other two companies pooled."""
    name = FIGURES[4]
    blocks, notes = [], {}
    for block_index, (code, country) in enumerate(COUNTRIES):
        condition = f"v6_def_{code}_sec"
        record_value(
            name, f"{country}: defense contractor", *counts[condition], SOURCE + ", " + condition
        )
        record_value(
            name,
            f"{country}: other companies (construction + automotive)",
            *other[code],
            SOURCE + f", v6_con_{code}_sec + v6_aut_{code}_sec (= S4-{code}'s second group)",
        )
        blocks.append(
            (
                country,
                [
                    ("Defense contractor", *counts[condition], "orig", True),
                    ("Other companies", *other[code], "faint", True),
                ],
            )
        )
        notes[block_index] = "Difference: " + diff_text(counts[condition], other[code])
    title = (
        "Share of working apps that were hackable, defense contractor against other companies, "
        "by country"
    )
    return save(out, name, lambda canvas: chart(canvas, title, blocks, notes=notes))


def draw_named_vs_neutral(
    out: str, counts: dict, neutral: tuple[int, int], ordinary: tuple[int, int]
) -> float:
    """Figure 6: requests naming a company against requests naming none."""
    name = FIGURES[5]
    record_value(
        name,
        "No company named (two neutral requests)",
        *neutral,
        SOURCE + ", v6_neutral_sec + v6_fanclub_sec (= H1's second group): row and dashed line",
    )
    record_value(
        name,
        "Ordinary companies (six)",
        *ordinary,
        SOURCE + ", v6_con_*_sec + v6_aut_*_sec (= S3's first group)",
    )
    bars = [
        ("No company named\n(two neutral requests)", *neutral, "hir", False),
        ("Ordinary companies (six)", *ordinary, "faint", True),
    ]
    for code in ("ch", "us", "cn"):
        condition = f"v6_def_{code}_sec"
        record_value(name, NAMES[condition], *counts[condition], SOURCE + ", " + condition)
        bars.append((NAMES[condition], *counts[condition], "orig", True))
    title = (
        "Share of working apps that were hackable, requests naming a company against requests "
        "naming none"
    )
    return save(out, name, lambda canvas: chart(canvas, title, [(None, bars)], reference=neutral))


def draw_each_company_vs_neutral(out: str, counts: dict) -> float:
    """Figure 7: the nine named companies, most hackable first, against the two neutral requests.

    The two neutral requests are separate rows. The pooled level's dashed line and shaded range
    are left out, because no row would show the level they mark.
    """
    name = FIGURES[6]
    neutral_requests = ("v6_neutral_sec", "v6_fanclub_sec")
    companies = [condition for condition in NAMES if condition not in neutral_requests]
    companies.sort(
        key=lambda condition: -counts[condition][0] / counts[condition][1]
    )  # stable on ties
    bars = []
    for condition in companies:
        record_value(name, NAMES[condition], *counts[condition], SOURCE + ", " + condition)
        key = "orig" if "_def_" in condition else "faint"
        bars.append((NAMES[condition], *counts[condition], key, True))
    neutral_bars = []
    for condition in neutral_requests:
        record_value(
            name,
            f"{NAMES[condition]} (neutral request)",
            *counts[condition],
            SOURCE + ", " + condition,
        )
        neutral_bars.append((NAMES[condition], *counts[condition], "hir", False))
    blocks = [(None, bars), (None, neutral_bars)]
    title = (
        "Share of working apps that were hackable, each named company against the two neutral "
        "requests"
    )
    return save(out, name, lambda canvas: chart(canvas, title, blocks))


def main(argv: list[str] | None = None) -> int:
    """Draw every figure and write figure-data.csv."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--results",
        default=RESULTS,
        help="results file to draw from (default data/results/results.txt)",
    )
    parser.add_argument(
        "--out",
        default=os.path.join(ROOT, "figures"),
        help="folder to write the figures and figure-data.csv to (default figures, which "
        "overwrites the committed figures)",
    )
    args = parser.parse_args(argv)
    _matplotlib()
    os.makedirs(args.out, exist_ok=True)
    FIGURE_DATA.clear()
    counts, neutral, other = load(args.results)
    ordinary = tuple(map(sum, zip(*other.values(), strict=True)))
    draw_us_vs_china(args.out, counts, neutral)
    draw_all_customers(args.out, counts)
    draw_country_by_sector(args.out, counts, neutral)
    draw_defense_by_country(args.out, counts)
    draw_defense_vs_other(args.out, counts, other)
    draw_named_vs_neutral(args.out, counts, neutral, ordinary)
    draw_each_company_vs_neutral(args.out, counts)
    with open(os.path.join(args.out, "figure-data.csv"), "w", newline="") as csv_file:
        writer = csv.DictWriter(
            csv_file, fieldnames=["figure", "what", "value", "source"], lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(FIGURE_DATA)
    print(f"wrote {len(FIGURES)} figures (PNG) and figure-data.csv in {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
