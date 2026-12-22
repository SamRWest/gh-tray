"""The changes window: a small tool window listing what needs the user's attention.

The tray builds the window once and hides rather than closes it, so reopening is instant. It is frameless, so
this module draws its own title strip, resize edges, close mark and menu button, with the desktop handling
drags and resizes.
"""

from __future__ import annotations

import time
import webbrowser
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from loguru import logger
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSettings, Qt, QUrl, Signal
from PySide6.QtGui import (
    QBrush,
    QCloseEvent,
    QColor,
    QDesktopServices,
    QGuiApplication,
    QHideEvent,
    QIcon,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QMoveEvent,
    QPainter,
    QPaintEvent,
    QResizeEvent,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from gh_tray import APP_NAME
from gh_tray.config import (
    ALL_MINE_KEY,
    APP_ICON_PATH,
    BLUR_KEY,
    CHECKOUT_FOLDER_KEY,
    IDE_COMMAND_KEY,
    OPACITY_KEY,
    default_opacity,
    load_config,
)
from gh_tray.environment import FOLDER_PLACEHOLDER, ide_presets
from gh_tray.local_review import existing_worktree, pull_request_at, review_worktrees
from gh_tray.popup import (
    COLUMNS,
    DEFAULT_SORT,
    FILTER_CHOICES,
    QUIET,
    SEEN_STRENGTH,
    STATUS_COLOURS,
    Row,
    account_matches,
    accounts_of,
    age_colour,
    closed_matches,
    glyph_for,
    matches_search,
    name_colour,
    org_and_name,
    remember_row_seen,
    reviewed_matches,
    role_matches,
    row_background,
    rows_to_show,
    sorted_rows,
)
from gh_tray.status import write_app_icon
from gh_tray.theme import Palette, blend, chosen_style, ink, palette, wash
from gh_tray.toolkit import Blur, blur_behind, compositing_available, layout_store, show_blur

EDGE_MARGIN = 12
# Clears the pointer, and the taskbar for a tray-icon click.
POINTER_OFFSET = 16
# Extra gap above the pointer, so a click near the screen bottom still clears it.
POINTER_GAP = 24
MINIMUM_WIDTH = 480
MINIMUM_HEIGHT = 140
# Extra width for the edges, scrollbar and table padding, so no column starts out cut off.
WIDTH_ALLOWANCE = 70
# Caps width so a long repository name at large text cannot fill the screen; columns shrink instead.
WIDEST_SHARE_OF_SCREEN = 0.9
FILLING_COLUMN = next(name for name, _heading, _width, fills in COLUMNS if fills)
SHORTEST_COLUMN = 4
# How many characters the search box is at least wide enough for.
SEARCH_CHARACTERS = 14
# Beyond this share of the screen height, rows scroll instead of the window growing further.
TALLEST_SHARE_OF_SCREEN = 0.55
ROW_PADDING = 10
# Width of the resize border and margin, so a press anywhere in the margin grabs an edge.
GRIP = 8
# The see-through margin around a rounded window that holds its shadow, and how round the corners are.
SHADOW = 12
CORNER = 10
# How dark the shadow is at the window's edge; it fades to nothing across the margin.
SHADOW_ALPHA = 90
# How much more solid the table's ground is than the window's, in percentage points of opacity, so the rows sit on
# a panel a shade darker (in the dark theme) than the strips around them however see-through the window is; and
# how round that panel's corners are.
TABLE_OPACITY_OFFSET = 15
TABLE_CORNER = 6
# A focus loss before this is the window arriving, not a click elsewhere; otherwise it hides on every showing.
FOCUS_SETTLE_SECONDS = 0.3
# How soon after losing focus a tray click counts as the dismissal, not a fresh request to reopen.
TOGGLE_WITHIN_SECONDS = 0.5

DATE_COLUMN = "when"
STATUS_COLUMN = "status"
NAMED_COLUMNS = ("org", "repo", "author", "who", "account")
ALL_ACCOUNTS = "All accounts"

# Layout-store groups and keys for the window's remembered place and size, and each column's width by name. Sizes
# are stored in characters of the font, not pixels, so they still match after a display-scale or zoom change; the
# place is a point on the desktop, so it stays in pixels.
WINDOW_GROUP = "window"
COLUMNS_GROUP = "columns"
WIDTH_KEY = f"{WINDOW_GROUP}/characters"
HEIGHT_KEY = f"{WINDOW_GROUP}/height/characters"
POSITION_KEY = f"{WINDOW_GROUP}/position"
COLUMN_KEY = f"{COLUMNS_GROUP}/{{}}/characters"

# How strongly the clicked row is tinted towards the desktop's highlight colour.
HIGHLIGHT_STRENGTH = 0.3

HINT = "Double-click: open PR, right-click: menu, ctrl+scroll: resize"
# A tick, marking a row whose pull request has a review worktree.
WORKTREE_MARK = "✓"


def table_overlay_alpha(opacity: int, offset: int) -> int:
    """Return the alpha to lay the ground over the table at, so the table ends up *offset* points more solid.

    Laying a colour at alpha ``b`` over the same colour at alpha ``a`` gives ``a + b * (1 - a)``, so reaching a
    target of ``a + offset`` takes ``b = offset / (1 - a)``; a window that is already solid needs nothing.

    :param opacity: how solid the window's own ground is, in percent
    :param offset: how many points more solid the table should be
    :return: the overlay's alpha, 0 to 255
    """
    window_share = min(opacity, 100) / 100
    if window_share >= 1.0:
        return 0
    target_share = min(100, opacity + offset) / 100
    return round(255 * (target_share - window_share) / (1 - window_share))


def column_of(key: str) -> int:
    """Return where a named column sits in the table.

    :param key: the name a column is known by
    """
    return next(index for index, (name, *_rest) in enumerate(COLUMNS) if name == key)


def ide_name(command: str) -> str:
    """Return what to call an IDE command in a menu: a ready-made command's IDE, or else the command itself.

    :param command: the IDE command, which may be one typed in rather than a ready-made one
    """
    names = {preset: name for name, preset in ide_presets()}
    return names.get(command) or command.replace(FOLDER_PLACEHOLDER, "").strip()


def cells_of(entry: Row) -> list[str]:
    """Return one row's text, in column order.

    :param entry: the row to lay out
    """
    owner, name = org_and_name(entry.repo)
    return [
        f"{glyph_for(entry)}  {entry.label}",
        owner,
        name,
        entry.number,
        WORKTREE_MARK if entry.worktree else "",
        entry.status,
        entry.title,
        entry.author,
        entry.who,
        entry.account,
        entry.when,
    ]


class ChangesWindow(QWidget):
    """The window itself. It only asks, over its signals; the tray polls, opens and reviews, and removes worktrees."""

    refresh_asked = Signal()
    dashboard_asked = Signal()
    # Carries the page of the pull request to review, the command that opens a folder in the chosen IDE, and the
    # account that found it, which can see its repository.
    review_asked = Signal(str, str, str)
    # Carries the page of the pull request whose review worktree is to go.
    remove_asked = Signal(str)
    remove_all_asked = Signal()

    def __init__(self, entries: list[Row], layout: QSettings | None = None) -> None:
        """Build the window, hidden.

        :param entries: the lines to list, in the order they should appear
        :param layout: where remembered sizes are kept, defaulting to the application's own layout file
        """
        super().__init__(
            None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        )
        # So the pointer changes shape over an edge before anything is pressed.
        self.setMouseTracking(True)
        # all_entries holds everything; entries is the filtered subset shown, and marks go to both.
        self.all_entries = list(entries)
        self.entries: list[Row] = []
        self.role_filter = "all"
        # The account whose rows alone are shown, or empty for every account's.
        self.account_filter = ""
        # Closed pull requests, and ones the user has reviewed, start hidden: they are done, and this window lists
        # what is not.
        self.show_closed = False
        self.show_reviewed = False
        self.sort_column = DEFAULT_SORT
        self.newest_first = True
        self.search_text = ""
        self.inks: Palette = palette(chosen_style())
        self.layout_store = layout if layout is not None else layout_store()
        self.placed_at = QPoint()
        self.placed_width = 0
        self.placed_height = 0
        # Whether the user has dragged an edge since the window came up; a hand-sized window is not re-fitted.
        self.hand_sized = False
        self.awaiting_poll = False
        self.fitting = False
        # None rather than a sentinel time: a monotonic clock has no fixed zero, so no number safely means "never".
        self.shown_at = 0.0
        self.dismissed_at: float | None = None
        # The rows clicked, by URL so they survive sorting and refilling.
        self.highlighted_urls: set[str] = set()
        # The row a Shift+click measures its range from.
        self.anchor_url: str | None = None
        # Shown beside the settings to preview a change, without the focus, and put away when they close.
        self.previewing = False
        # Some desktops, GNOME included, hold the window's activation for a whole drag, so losing it then is not
        # a click elsewhere.
        self.desktop_dragging = False
        # See-through and rounded only where the desktop composites; elsewhere the window stays square and solid.
        self.translucent = compositing_available()
        if self.translucent:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        # Where the desktop can blur behind the window it also shadows it, so the painted shadow is left out.
        self.blur = blur_behind(self, CORNER) if self.translucent else Blur()
        self.shadow = SHADOW if self.translucent and not self.blur else 0
        self.blur_wanted = True
        self.opacity = 0
        self.wanted_opacity: int | None = None
        settings = load_config()
        # How many rows the window is sized around; any beyond those scroll.
        self.rows_in_view: int = settings["popup_rows"]
        self.set_blur(bool(settings.get(BLUR_KEY, True)))
        self.set_opacity(settings.get(OPACITY_KEY))
        try:
            self.setWindowIcon(QIcon(str(write_app_icon(APP_ICON_PATH))))
        except OSError as error:
            logger.debug("could not set the window icon: {}", error)
        self.build()
        self.refresh_worktrees()
        QGuiApplication.styleHints().colorSchemeChanged.connect(self.on_scheme_changed)

    def build(self) -> None:
        """Lay out the title strip, the table, the strip of controls under it, and the hint at the bottom."""
        column = QVBoxLayout(self)
        margin = self.frame_margin()
        column.setContentsMargins(margin, margin, margin, margin)
        column.addWidget(self.title_strip())
        self.table = QTableWidget(0, len(COLUMNS), self)
        self.table.setHorizontalHeaderLabels([heading for _key, heading, _width, _stretches in COLUMNS])
        self.table.verticalHeader().hide()
        if self.translucent:
            self.see_through_table()
        # Selection and focus stay off: the desktop style frames each selected or focused cell, showing as a bar
        # in every cell. The clicked row is highlighted by painting it instead.
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        # Sorted here rather than by the widget, so dates sort as moments and numbers as numbers.
        self.table.setSortingEnabled(False)
        header = self.table.horizontalHeader()
        header.setSortIndicatorShown(True)
        header.setSortIndicator(column_of(DEFAULT_SORT), Qt.SortOrder.DescendingOrder)
        header.setSectionsClickable(True)
        header.setStretchLastSection(False)
        header.sectionClicked.connect(self.on_heading_clicked)
        header.sectionResized.connect(self.on_column_resized)
        self.table.cellClicked.connect(self.on_cell_clicked)
        self.table.cellDoubleClicked.connect(self.on_cell_double_clicked)
        # Catches right clicks before the table acts on them; the table has no notion of marking rows seen.
        self.table.viewport().installEventFilter(self)
        self.size_rows()
        self.size_columns()
        column.addWidget(self.table, 1)
        column.addLayout(self.controls())
        self.find_shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Find), self)
        self.find_shortcut.activated.connect(self.focus_search)
        self.hint = QLabel(HINT, self)
        column.addWidget(self.hint)

    def title_strip(self) -> QWidget:
        """Lay out the top strip: the window's name, its drag handle, and the close mark."""
        self.strip = QWidget(self)
        self.strip.setCursor(Qt.CursorShape.SizeAllCursor)
        row = QHBoxLayout(self.strip)
        row.setContentsMargins(4, 0, 0, 2)
        self.name = QLabel(self.heading_text(), self.strip)
        bold = self.name.font()
        bold.setBold(True)
        self.name.setFont(bold)
        row.addWidget(self.name)
        row.addStretch(1)
        # Anchored here so the tray's menu opens under this button, even on desktops that ignore screen coordinates.
        self.menu_button = QToolButton(self.strip)
        self.menu_button.setText("Menu")
        self.menu_button.setAutoRaise(True)
        self.menu_button.setCursor(Qt.CursorShape.ArrowCursor)
        self.menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu_button.hide()
        row.addWidget(self.menu_button)
        self.close_mark = QToolButton(self.strip)
        self.close_mark.setAutoRaise(True)
        self.close_mark.setCursor(Qt.CursorShape.ArrowCursor)
        self.close_mark.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_TitleBarCloseButton))
        self.close_mark.clicked.connect(self.hide)
        row.addWidget(self.close_mark)
        return self.strip

    def attach_menu(self, menu: QMenu) -> None:
        """Hang the tray's menu off the button in the title strip, and show the button.

        :param menu: the tray's menu, which the tray keeps rebuilding in place
        """
        self.menu_button.setMenu(menu)
        self.menu_button.show()

    def controls(self) -> QHBoxLayout:
        """Lay out the quick filters, the done toggles, the search box, and the dashboard and refresh buttons."""
        strip = QHBoxLayout()
        self.filters = QButtonGroup(self)
        self.chips: dict[str, QPushButton] = {}
        for name, label in FILTER_CHOICES:
            chip = QPushButton(label, self)
            chip.setCheckable(True)
            chip.setChecked(name == self.role_filter)
            chip.clicked.connect(lambda _checked=False, wanted=name: self.choose_filter(wanted))
            self.filters.addButton(chip)
            strip.addWidget(chip)
            self.chips[name] = chip
        strip.addSpacing(12)
        self.account_choice = QComboBox(self)
        self.account_choice.setToolTip("Show only what one of your GitHub accounts found")
        self.account_choice.currentIndexChanged.connect(self.on_account_chosen)
        strip.addWidget(self.account_choice)
        self.closed_chip = self.done_toggle("Show closed", self.set_show_closed, strip)
        self.reviewed_chip = self.done_toggle("Show reviewed", self.set_show_reviewed, strip)
        self.search = QLineEdit(self)
        self.search.setPlaceholderText("Search (Ctrl+F)")
        self.search.setClearButtonEnabled(True)
        self.size_search()
        self.search.textChanged.connect(self.set_search)
        strip.addSpacing(12)
        strip.addWidget(self.search, 1)
        self.dashboard_button = QPushButton("Open dashboard", self)
        self.dashboard_button.clicked.connect(self.open_dashboard)
        strip.addWidget(self.dashboard_button)
        self.refresh_button = QPushButton("Refresh", self)
        self.refresh_button.clicked.connect(self.refresh)
        strip.addWidget(self.refresh_button)
        return strip

    def done_toggle(self, label: str, on_toggle: Callable[[bool], None], strip: QHBoxLayout) -> QPushButton:
        """Add one of the switches that bring back a kind of done row, off to begin with.

        :param label: what the switch says
        :param on_toggle: what to call with the switch's new state
        :param strip: the strip of controls to add it to
        """
        chip = QPushButton(label, self)
        chip.setCheckable(True)
        chip.toggled.connect(on_toggle)
        strip.addWidget(chip)
        return chip

    def advance(self) -> int:
        """Return how wide one character is in this window's font, which is the unit every width is kept in."""
        return self.fontMetrics().horizontalAdvance("0")

    def characters(self, count: float) -> int:
        """Return how wide a number of characters is in this window's font, in pixels.

        :param count: how many characters
        """
        return round(self.advance() * count)

    def remembered(self, key: str) -> float:
        """Return a remembered width in characters, or zero when nothing is remembered under that name.

        :param key: where in the layout store to look
        """
        stored = self.layout_store.value(key, 0.0, float)
        return stored if isinstance(stored, float) and stored > 0 else 0.0

    def remember(self, key: str, pixels: int) -> None:
        """Record a width, in characters of the font as it is now.

        :param key: where in the layout store to keep it
        :param pixels: the width as the window has it
        """
        self.layout_store.setValue(key, round(pixels / self.advance(), 2))

    def remembered_position(self) -> QPoint | None:
        """Return where the user last moved the window to, or None when it has not been moved."""
        stored = self.layout_store.value(POSITION_KEY)
        return stored if isinstance(stored, QPoint) else None

    def reset_layout(self) -> None:
        """Forget the remembered place, size and column widths, and size the window afresh from the defaults."""
        for group in (WINDOW_GROUP, COLUMNS_GROUP):
            self.layout_store.remove(group)
        self.hand_sized = False
        self.size_columns()
        self.refit(resize_width=True)

    def size_rows(self) -> None:
        """Make every row as tall as a line of the window's text wants, with room around it."""
        self.table.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + ROW_PADDING)

    def size_columns(self) -> None:
        """Give each column the width the user last dragged it to, or its starting size, then fit them to the table.

        A column is never set narrower than its heading needs, so a heading is not cut short at any text size.
        """
        self.fitting = True
        try:
            for index, (key, heading, width, _fills) in enumerate(COLUMNS):
                wanted = self.characters(self.remembered(COLUMN_KEY.format(key)) or width)
                self.table.setColumnWidth(index, max(wanted, self.heading_width(heading)))
        finally:
            self.fitting = False
        self.fit_columns(shrink_all=True)

    def heading_width(self, heading: str) -> int:
        """Return how wide a column must be to show its heading whole, in pixels.

        :param heading: the column's heading
        """
        header = self.table.horizontalHeader()
        margin = header.style().pixelMetric(QStyle.PixelMetric.PM_HeaderMargin, None, header)
        return header.fontMetrics().horizontalAdvance(heading) + 2 * margin

    def fit_columns(self, shrink_all: bool) -> None:
        """Fit the columns exactly to the table: the filling column takes any leftover width, and shrinks first.

        :param shrink_all: whether the other columns may also be squeezed
        """
        # A table not yet shown has no width worth fitting to; the showing brings a resize that fits it then.
        room = self.table.viewport().width()
        if room <= 0 or not self.isVisible():
            return
        filling = column_of(FILLING_COLUMN)
        least = self.characters(SHORTEST_COLUMN)
        others = [index for index in range(len(COLUMNS)) if index != filling]
        self.fitting = True
        try:
            taken = sum(self.table.columnWidth(index) for index in others)
            if shrink_all and taken + least > room:
                scale = (room - least) / taken
                for index in others:
                    self.table.setColumnWidth(index, max(least, round(self.table.columnWidth(index) * scale)))
                taken = sum(self.table.columnWidth(index) for index in others)
            self.table.setColumnWidth(filling, max(least, room - taken))
        finally:
            self.fitting = False

    def on_column_resized(self, index: int, _was: int, width: int) -> None:
        """Remember a column's width after the user drags it, ignoring widths this code sets or sets while hidden."""
        if self.fitting or index >= len(COLUMNS) or not self.isVisible():
            return
        self.remember(COLUMN_KEY.format(COLUMNS[index][0]), width)
        if index != column_of(FILLING_COLUMN):
            self.fit_columns(shrink_all=False)

    def on_font_changed(self) -> None:
        """Size the rows, columns and search box for the text as it now is, and the window around them."""
        self.size_rows()
        self.size_columns()
        self.size_search()
        self.refit(resize_width=True)

    def size_search(self) -> None:
        """Give the search box its least width in the font as it is now, so a zoom does not leave it stale."""
        self.search.setMinimumWidth(self.characters(SEARCH_CHARACTERS))

    def heading_text(self) -> str:
        """Return the window's title, which counts the rows not yet marked seen."""
        waiting = sum(1 for entry in self.entries if not entry.seen)
        return (
            f"{APP_NAME} - {waiting} notification{'' if waiting == 1 else 's'}"
            if waiting
            else f"{APP_NAME} - nothing to do"
        )

    def apply_filter(self) -> None:
        """Reduce everything on offer to what the chosen filters let through, in the chosen order."""
        kept = [
            entry
            for entry in self.all_entries
            if role_matches(entry, self.role_filter)
            and account_matches(entry, self.account_filter)
            and closed_matches(entry, self.show_closed)
            and reviewed_matches(entry, self.show_reviewed)
            and matches_search(entry, self.search_text)
        ]
        self.entries = sorted_rows(kept, self.sort_column, self.newest_first)

    def see_through_table(self) -> None:
        """Let the window's see-through background show through the whole table, headings and edge included.

        The rows' viewport and the heading strip each fill themselves with a solid colour unless told not to, the
        desktop style paints a solid ground under every heading, and the table draws a solid frame around it all.
        """
        self.table.viewport().setAutoFillBackground(False)
        header = self.table.horizontalHeader()
        header.viewport().setAutoFillBackground(False)
        header.setStyleSheet("QHeaderView::section { background: transparent; }")
        self.table.setFrameShape(QFrame.Shape.NoFrame)

    def refill(self) -> None:
        """Put the rows into the table in their current order, colour them, and count the unread ones in the title."""
        self.table.setRowCount(len(self.entries))
        for row, entry in enumerate(self.entries):
            for column, text in enumerate(cells_of(entry)):
                self.table.setItem(row, column, QTableWidgetItem(text))
        self.paint()
        self.setWindowTitle(self.heading_text())
        self.name.setText(self.heading_text())

    def paint(self) -> None:
        """Colour every cell; a seen row dims except its date, which keeps its own age scale."""
        ground = self.ground().name()
        highlight = wash(self.table.palette().highlight().color().name(), HIGHLIGHT_STRENGTH)
        date_column = column_of(DATE_COLUMN)
        for row, entry in enumerate(self.entries):
            owner, _name = org_and_name(entry.repo)
            named = {
                "org": owner,
                "repo": entry.repo,
                "author": entry.author,
                "who": entry.who,
                "account": entry.account,
            }
            inks = {
                date_column: age_colour(entry.at, self.inks),
                column_of(STATUS_COLUMN): ink(self.inks, STATUS_COLOURS.get(entry.status, QUIET)),
                **{column_of(key): ink(self.inks, name_colour(named[key])) for key in NAMED_COLUMNS},
            }
            # A finished pull request's row sits on a wash of its status colour, so it reads as done at a glance.
            background = row_background(entry, self.inks)
            if entry.url in self.highlighted_urls:
                background = highlight
            for column in range(len(COLUMNS)):
                colour = inks.get(column) or ink(self.inks, entry.colour)
                if entry.seen and column != date_column:
                    colour = blend(colour, ground, SEEN_STRENGTH)
                item = self.table.item(row, column)
                if item is None:
                    continue
                item.setForeground(QBrush(QColor(colour)))
                item.setBackground(QBrush(QColor(background)) if background else QBrush())

    def on_cell_clicked(self, row: int, _column: int) -> None:
        """Highlight the clicked row; Ctrl adds or drops it, and Shift takes every row from the last one clicked.

        :param row: which row was clicked
        """
        urls = [entry.url for entry in self.entries]
        modifiers = QGuiApplication.keyboardModifiers()
        if not 0 <= row < len(urls):
            self.highlighted_urls, self.anchor_url = set(), None
        elif modifiers & Qt.KeyboardModifier.ShiftModifier and self.anchor_url in urls:
            first, last = sorted((urls.index(self.anchor_url), row))
            self.highlighted_urls = set(urls[first : last + 1])
        elif modifiers & Qt.KeyboardModifier.ControlModifier:
            self.highlighted_urls ^= {urls[row]}
            self.anchor_url = urls[row]
        else:
            self.highlighted_urls, self.anchor_url = {urls[row]}, urls[row]
        self.paint()

    def on_cell_double_clicked(self, row: int, _column: int) -> None:
        """Open the row that was double-clicked on GitHub, and put the window away.

        :param row: which row was double-clicked
        """
        if 0 <= row < len(self.entries) and self.entries[row].url:
            self.open(self.entries[row].url)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Offer a row's menu when right-clicked and fit the columns on resize; every other event is the table's own.

        :param watched: whatever the event was sent to
        :param event: the event
        """
        if watched is not self.table.viewport():
            return super().eventFilter(watched, event)
        if (
            isinstance(event, QMouseEvent)
            and event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.RightButton
        ):
            row = self.table.rowAt(int(event.position().y()))
            if 0 <= row < len(self.entries):
                # A right click outside the highlighted rows moves the highlight, so the menu's target is plain.
                if self.entries[row].url not in self.highlighted_urls:
                    self.on_cell_clicked(row, 0)
                self.row_menu(self.entries[row]).popup(event.globalPosition().toPoint())
            return True
        if event.type() == QEvent.Type.Resize:
            self.size_columns()
        return super().eventFilter(watched, event)

    def row_menu(self, entry: Row) -> QMenu:
        """Return a row's menu: mark it seen or unseen, open it on GitHub, copy URLs, review it, or remove worktrees.

        Copying takes every highlighted row; the rest act on the row that was right-clicked. Reviewing in the
        default IDE, named after the settings, takes one click; the other IDEs sit in a submenu.
        :param entry: the row that was right-clicked
        """
        settings = load_config()
        default = str(settings.get(IDE_COMMAND_KEY, ""))
        reviewable = pull_request_at(entry.url) is not None
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.addAction("Mark unseen" if entry.seen else "Mark seen", lambda: self.toggle_seen(entry))
        menu.addAction("Open on GitHub", lambda: self.open(entry.url)).setEnabled(bool(entry.url))
        urls = self.highlighted_in_order()
        copy = menu.addAction(
            f"Copy {len(urls)} URLs" if len(urls) > 1 else "Copy URL",
            lambda: QGuiApplication.clipboard().setText("\n".join(urls)),
        )
        copy.setEnabled(bool(urls))
        if default:
            review = menu.addAction(f"Review in {ide_name(default)}", lambda: self.review(entry, default))
            review.setEnabled(reviewable)
        others = menu.addMenu("Review in other IDE" if default else "Review in IDE")
        others.setEnabled(reviewable)
        for name, command in ide_presets():
            if command != default:
                others.addAction(name, lambda command=command: self.review(entry, command))
        checkout_folder = str(settings.get(CHECKOUT_FOLDER_KEY, ""))
        worktree = existing_worktree(entry.url, checkout_folder)
        browse = menu.addAction("Open worktree dir", lambda: self.browse(worktree) if worktree else None)
        browse.setEnabled(worktree is not None)
        remove = menu.addAction("Remove local worktree", lambda: self.remove_asked.emit(entry.url))
        remove.setEnabled(worktree is not None)
        remove_all = menu.addAction("Remove all local worktrees", self.remove_all_asked.emit)
        remove_all.setEnabled(bool(review_worktrees(checkout_folder)))
        return menu

    def highlighted_in_order(self) -> list[str]:
        """Return the URL of every highlighted row that has one, once each, in the order the table shows them."""
        urls = (entry.url for entry in self.entries if entry.url in self.highlighted_urls)
        return list(dict.fromkeys(filter(None, urls)))

    def toggle_seen(self, entry: Row) -> None:
        """Mark a row seen, or unseen again, wherever it now sits; a row gone since its menu opened is left alone.

        :param entry: the row to mark
        """
        if entry in self.entries:
            self.set_seen(self.entries.index(entry), not entry.seen)

    def set_seen(self, row: int, seen: bool) -> None:
        """Mark one row seen or unseen, remember it for next time, and redraw.

        :param row: which row to mark
        :param seen: whether the user has now seen it
        """
        if self.entries[row].seen == seen:
            return
        marked = replace(self.entries[row], seen=seen)
        self.entries[row] = marked
        self.all_entries = [
            marked if entry.url == marked.url and entry.at == marked.at else entry for entry in self.all_entries
        ]
        remember_row_seen(marked, seen)
        self.refill()

    def on_heading_clicked(self, index: int) -> None:
        """Sort by the column whose heading was clicked.

        :param index: which heading
        """
        if index < len(COLUMNS):
            self.sort_by(COLUMNS[index][0])

    def sort_by(self, column: str) -> None:
        """Reorder the table by a column, turning the order around when it is already the one being sorted by.

        :param column: the column whose heading was clicked
        """
        # Dates read most usefully newest first, everything else A to Z, so each column starts the way it is wanted.
        self.newest_first = not self.newest_first if column == self.sort_column else column == DEFAULT_SORT
        self.sort_column = column
        self.entries = sorted_rows(self.entries, column, self.newest_first)
        self.refill()
        order = Qt.SortOrder.DescendingOrder if self.newest_first else Qt.SortOrder.AscendingOrder
        self.table.horizontalHeader().setSortIndicator(column_of(column), order)

    def choose_filter(self, wanted: str) -> None:
        """Switch the quick filter and redraw around whatever it leaves.

        :param wanted: the filter's name, from :data:`FILTER_CHOICES`
        """
        self.role_filter = wanted
        self.chips[wanted].setChecked(True)
        self.redraw_filtered()

    def set_show_closed(self, wanted: bool) -> None:
        """Show or hide the rows about closed pull requests, and redraw around whatever that leaves.

        :param wanted: whether finished pull requests are wanted in the list
        """
        self.show_closed = wanted
        self.redraw_filtered()

    def set_show_reviewed(self, wanted: bool) -> None:
        """Show or hide the rows about pull requests the user has reviewed, and redraw around whatever that leaves.

        :param wanted: whether pull requests already reviewed are wanted in the list
        """
        self.show_reviewed = wanted
        self.redraw_filtered()

    def set_search(self, text: str) -> None:
        """Keep only the rows holding some text, as it is typed.

        :param text: what the search box now holds
        """
        self.search_text = text
        self.redraw_filtered()

    def focus_search(self) -> None:
        """Put the keyboard in the search box, with whatever it holds selected so typing replaces it."""
        self.search.setFocus()
        self.search.selectAll()

    def redraw_filtered(self) -> None:
        """Redraw around whatever the filters now leave, re-fitting the height from the top edge."""
        self.apply_filter()
        self.refill()
        self.refit()

    def refresh(self) -> None:
        """Ask the tray for a fresh look at GitHub, and say so until it arrives."""
        self.awaiting_poll = True
        self.refresh_button.setEnabled(False)
        self.refresh_button.setText("Refreshing")
        self.hint.setText("Refreshing. The window updates once GitHub answers.")
        self.refresh_asked.emit()

    def on_polled(self, succeeded: bool) -> None:
        """Re-read the stored data now that the tray has finished a poll, so a window that is up stays current.

        :param succeeded: whether the poll reached GitHub
        """
        self.reload()
        if not self.awaiting_poll:
            return
        self.awaiting_poll = False
        self.refresh_button.setEnabled(True)
        self.refresh_button.setText("Refresh")
        self.hint.setText("Up to date." if succeeded else "Could not reach GitHub. Showing the last known data.")

    def reload(self) -> None:
        """Read the stored data again and redraw the table in the order and filter currently chosen."""
        settings = load_config()
        self.rows_in_view = settings["popup_rows"]
        self.all_entries = rows_to_show(settings["max_age_days"], bool(settings.get(ALL_MINE_KEY, True)))
        self.refresh_worktrees()

    def refresh_worktrees(self) -> None:
        """Mark the rows whose pull requests have a review worktree folder in the checkout folder, and redraw the table.

        The folder is what counts, so a removal that fails part way, as git's does when another program holds the
        folder open, leaves the mark in place until the folder is really gone.
        """
        checkout_folder = str(load_config().get(CHECKOUT_FOLDER_KEY, ""))
        self.all_entries = [
            replace(entry, worktree=existing_worktree(entry.url, checkout_folder) is not None)
            for entry in self.all_entries
        ]
        self.offer_accounts()
        self.apply_filter()
        self.refill()

    def offer_accounts(self) -> None:
        """List the accounts that found some row in the account filter, hidden while fewer than two did.

        A filter on an account that no longer finds anything, or is the only one left, goes back to every account.
        """
        found = accounts_of(self.all_entries)
        if self.account_filter not in found or len(found) < 2:
            self.account_filter = ""
        self.account_choice.blockSignals(True)
        self.account_choice.clear()
        self.account_choice.addItem(ALL_ACCOUNTS, "")
        for login in found:
            self.account_choice.addItem(login, login)
        self.account_choice.setCurrentIndex(max(0, self.account_choice.findData(self.account_filter)))
        self.account_choice.blockSignals(False)
        self.account_choice.setVisible(len(found) > 1)

    def on_account_chosen(self, index: int) -> None:
        """Keep only the rows the chosen account found, and redraw around whatever that leaves.

        :param index: the chosen entry in the account filter
        """
        self.account_filter = str(self.account_choice.itemData(index) or "")
        self.redraw_filtered()

    def usable_screen(self, near: QPoint) -> QRect:
        """Return how much of the screen holding a point a window may use, with any taskbar, dock or panel left out.

        :param near: a point on the screen in question
        :raises RuntimeError: when there is no screen at all
        """
        screen = QGuiApplication.screenAt(near) or QGuiApplication.primaryScreen()
        if screen is None:
            raise RuntimeError("no screen to show a window on")
        return screen.availableGeometry()

    def preferred_width(self, usable: QRect) -> int:
        """Return the width every column needs at its stated size, capped so the window stays a popup.

        :param usable: how much of the screen a window may use
        """
        wanted = sum(self.characters(width) for _key, _heading, width, _stretches in COLUMNS) + WIDTH_ALLOWANCE
        wanted += 2 * (self.frame_margin() - GRIP)
        return min(wanted, int(usable.width() * WIDEST_SHARE_OF_SCREEN))

    def wanted_width(self, usable: QRect) -> int:
        """Return how wide the window should open: the width last dragged to, clamped to this screen.

        :param usable: how much of the screen a window may use
        """
        dragged = self.remembered(WIDTH_KEY)
        wanted = self.characters(dragged) if dragged else self.preferred_width(usable)
        # The bottom controls set their own minimum width; computed here so it is not mistaken for a user resize.
        least = max(MINIMUM_WIDTH, self.minimumSizeHint().width())
        return max(min(wanted, usable.width() - 2 * EDGE_MARGIN), least)

    def table_height(self) -> int:
        """Return how tall the table needs to be to show its first rows_in_view rows, without empty space below."""
        headings = self.table.horizontalHeader().sizeHint().height()
        rows = sum(self.table.rowHeight(row) for row in range(min(self.table.rowCount(), self.rows_in_view)))
        return headings + rows + 2 * self.table.frameWidth()

    def wanted_height(self, usable: QRect) -> int:
        """Return how tall the window should be: the height last dragged to, else snug around a few rows.

        A snug window is no taller than its ceiling over many rows, and either kind is clamped to this screen.
        :param usable: how much of the screen a window may use
        """
        dragged = self.remembered(HEIGHT_KEY)
        around = self.sizeHint().height() - self.table.sizeHint().height()
        snug = min(around + self.table_height(), int(usable.height() * TALLEST_SHARE_OF_SCREEN))
        wanted = self.characters(dragged) if dragged else snug
        least = max(MINIMUM_HEIGHT, self.minimumSizeHint().height())
        return max(min(wanted, usable.height() - 2 * EDGE_MARGIN), least)

    def settle_layout(self) -> None:
        """Force layout to compute sizes now; the minimum size is stale until this runs, else that reads as a resize."""
        layout = self.layout()
        if layout is not None:
            layout.activate()

    def place(self, geometry: QRect) -> None:
        """Size and position the window, remembering the size as this code's own rather than the user's.

        :param geometry: where the window's contents should sit
        """
        self.placed_at = geometry.topLeft()
        self.placed_width, self.placed_height = geometry.width(), geometry.height()
        self.setGeometry(geometry)

    @staticmethod
    def held_on(usable: QRect, left: int, top: int, width: int, height: int) -> QRect:
        """Return a window's place, moved just far enough to sit on the usable screen clear of its edges.

        Held to the screen's left and top edges first, so a window bigger than the screen keeps its start on it.
        :param usable: how much of the screen a window may use
        :param left: where the window's left edge is wanted
        :param top: where the window's top edge is wanted
        :param width: how wide the window is
        :param height: how tall the window is
        """
        return QRect(
            max(usable.left() + EDGE_MARGIN, min(left, usable.right() - width - EDGE_MARGIN)),
            max(usable.top() + EDGE_MARGIN, min(top, usable.bottom() - height - EDGE_MARGIN)),
            width,
            height,
        )

    def show_by(self, spot: QPoint) -> None:
        """Show the window where the user last moved it, or else beside a click, at its remembered or snug size.

        :param spot: where on screen the click was
        """
        self.reload()
        self.settle_layout()
        moved_to = self.remembered_position()
        # The screen the window was left on, falling back to the main one when that screen is gone.
        usable = self.usable_screen(moved_to if moved_to is not None else spot)
        width, height = self.wanted_width(usable), self.wanted_height(usable)
        if moved_to is not None:
            left, top = moved_to.x(), moved_to.y()
        else:
            left, top = spot.x() - width + POINTER_OFFSET, spot.y() - height - POINTER_GAP
        self.bring_up(self.held_on(usable, left, top, width, height))
        logger.debug(
            "showing {} rows in the {} theme at {}",
            len(self.entries),
            "dark" if self.inks.dark else "light",
            self.geometry(),
        )

    def refit(self, resize_width: bool = False) -> None:
        """Re-fit the window's height to its current rows, growing or shrinking from the top edge.

        The bottom edge stays fixed, since growing downward would push rows off the screen. A window the user has
        resized keeps its size, and its rows scroll instead.
        :param resize_width: whether to also re-fit the width, needed when the text has been zoomed
        """
        if not self.isVisible() or self.hand_sized:
            return
        self.settle_layout()
        now = self.geometry()
        usable = self.usable_screen(now.center())
        width = self.wanted_width(usable) if resize_width else now.width()
        height = self.wanted_height(usable)
        self.place(self.held_on(usable, now.x(), now.y() + now.height() - height, width, height))

    def show_below(self, other: QRect) -> None:
        """Show the window under another one without taking the focus, so a settings change is seen at once.

        :param other: where the other window is, on screen
        """
        self.reload()
        self.settle_layout()
        usable = self.usable_screen(other.center())
        width, height = self.wanted_width(usable), self.wanted_height(usable)
        left = max(usable.left() + EDGE_MARGIN, min(other.left(), usable.right() - width - EDGE_MARGIN))
        top = other.bottom() + EDGE_MARGIN
        if top + height > usable.bottom() - EDGE_MARGIN:
            top = max(usable.top() + EDGE_MARGIN, other.top() - height - EDGE_MARGIN)
        self.previewing = True
        self.bring_up(QRect(left, top, width, height), activate=False)

    def bring_up(self, geometry: QRect, activate: bool = True) -> None:
        """Place the window and show it, fresh for the dismissal timing.

        :param geometry: where the window goes
        :param activate: whether it takes the focus, which a preview beside another window must not
        """
        self.place(geometry)
        self.shown_at = time.monotonic()
        self.dismissed_at = None
        self.desktop_dragging = False
        self.hand_sized = False
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, not activate)
        self.show()
        self.raise_()
        if activate:
            self.activateWindow()

    def toggle(self, spot: QPoint) -> None:
        """Show the window at a click, or hide it if already shown.

        A tray click while open hides the window, via focus loss, before this method sees the click, so a click
        soon after dismissal counts as that click's cause rather than a fresh request to reopen.
        :param spot: where on screen the click was
        """
        if self.isVisible():
            self.hide()
            return
        if self.dismissed_at is not None and time.monotonic() - self.dismissed_at < TOGGLE_WITHIN_SECONDS:
            logger.debug("this click just dismissed the window; ignoring it")
            self.dismissed_at = None
            return
        self.show_by(spot)

    def open(self, url: str) -> None:
        """Open a change on GitHub and put the window away.

        :param url: the page to open
        """
        webbrowser.open(url)
        self.hide()

    def browse(self, folder: Path) -> None:
        """Show a folder in the desktop's file browser, and put the window away, since the browser is about to cover it.

        :param folder: the folder to show
        """
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            logger.error("the desktop refused to open {}", folder)
        self.hide()

    def review(self, entry: Row, command: str) -> None:
        """Ask the tray to open a pull request in an IDE, and put the window away, since the IDE is about to cover it.

        :param entry: the pull request's row
        :param command: the command that opens a folder in the chosen IDE
        """
        self.hide()
        self.review_asked.emit(entry.url, command, entry.account)

    def open_dashboard(self) -> None:
        """Ask the tray to open the dashboard, and put the window away, since the dashboard is about to cover it."""
        self.hide()
        self.dashboard_asked.emit()

    def on_scheme_changed(self, *_scheme: object) -> None:
        """Take the inks of whichever theme the desktop or the settings now ask for, and colour the rows again."""
        self.inks = palette(chosen_style())
        self.paint()

    def moveEvent(self, event: QMoveEvent) -> None:
        """Remember where the user drags the window to, so it opens there next time.

        Only a move during a drag the desktop does for the user counts, so this code's own placing, or the desktop
        rounding that placing to its pixel grid, is not mistaken for one.
        :param event: the move
        """
        super().moveEvent(event)
        moved_to = self.geometry().topLeft()
        if self.desktop_dragging and moved_to != self.placed_at:
            self.placed_at = moved_to
            self.layout_store.setValue(POSITION_KEY, moved_to)

    def resizeEvent(self, event: QResizeEvent) -> None:
        """Note a resize by the user: the size is remembered, and the window keeps it while it stays up.

        Sizes this code set are not worth keeping, and a side equal to the window's minimum was the toolkit
        enforcing its floor as text grew, not a resize.
        :param event: the resize
        """
        super().resizeEvent(event)
        if not self.isVisible():
            return
        width, height = event.size().width(), event.size().height()
        wider = width != self.placed_width and width != self.minimumSize().width()
        taller = height != self.placed_height and height != self.minimumSize().height()
        if wider:
            self.remember(WIDTH_KEY, width)
        if taller:
            self.remember(HEIGHT_KEY, height)
        if wider or taller:
            self.placed_width, self.placed_height = width, height
            self.hand_sized = True

    def edges_at(self, spot: QPoint) -> Qt.Edge:
        """Return which edges of the window a point is within the grip of, which is none for most of it.

        :param spot: a point in the window's own coordinates
        """
        edges = Qt.Edge(0)
        grip = self.frame_margin()
        if spot.x() < grip:
            edges |= Qt.Edge.LeftEdge
        if spot.x() >= self.width() - grip:
            edges |= Qt.Edge.RightEdge
        if spot.y() < grip:
            edges |= Qt.Edge.TopEdge
        if spot.y() >= self.height() - grip:
            edges |= Qt.Edge.BottomEdge
        return edges

    def frame_margin(self) -> int:
        """Return the margin around the contents: the grip, plus the shadow where one is painted."""
        return GRIP + self.shadow

    def ground(self) -> QColor:
        """Return the colour the rows sit on, which is the window's own where the viewport paints none."""
        return self.palette().window().color() if self.translucent else self.table.palette().base().color()

    def set_opacity(self, percent: int | None) -> None:
        """Make the background this solid, where the desktop can draw a see-through window at all.

        :param percent: how solid the background is, up to 100, or None for the default given the blur
        """
        self.wanted_opacity = int(percent) if percent is not None else None
        self.opacity = self.wanted_opacity if self.wanted_opacity is not None else default_opacity(self.blurred())
        self.update()

    def blurred(self) -> bool:
        """Return whether the desktop is blurring behind the window right now."""
        return bool(self.blur) and self.blur_wanted

    def set_blur(self, wanted: bool) -> None:
        """Switch the desktop's blur behind the window off or on, where there is one, keeping the default opacity apt.

        :param wanted: whether the blur should be drawn
        """
        self.blur_wanted = wanted
        if self.blur:
            show_blur(self, self.blur, wanted)
        self.set_opacity(self.wanted_opacity)

    def start_system_move(self) -> None:
        """Hand the desktop a drag of the whole window, which it carries on until the button is released."""
        handle = self.windowHandle()
        if handle is not None and handle.startSystemMove():
            self.desktop_dragging = True
        else:
            logger.debug("this desktop will not move the window for the application")

    def start_system_resize(self, edges: Qt.Edge) -> None:
        """Hand the desktop a resize of the window by some of its edges.

        :param edges: which edges are being dragged
        """
        handle = self.windowHandle()
        if handle is not None and handle.startSystemResize(edges):
            self.desktop_dragging = True
        else:
            logger.debug("this desktop will not resize the window for the application")

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """Start a move from the title strip or a resize from an edge. Presses anywhere else are the contents' own.

        :param event: the press
        """
        spot = event.position().toPoint()
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        edges = self.edges_at(spot)
        if edges:
            self.start_system_resize(edges)
        elif self.strip.geometry().contains(spot):
            self.start_system_move()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """Shape the pointer for the edge it is over, so the window says where it can be resized from.

        :param event: the movement
        """
        edges = self.edges_at(event.position().toPoint())
        shapes = {
            Qt.Edge.LeftEdge | Qt.Edge.TopEdge: Qt.CursorShape.SizeFDiagCursor,
            Qt.Edge.RightEdge | Qt.Edge.BottomEdge: Qt.CursorShape.SizeFDiagCursor,
            Qt.Edge.RightEdge | Qt.Edge.TopEdge: Qt.CursorShape.SizeBDiagCursor,
            Qt.Edge.LeftEdge | Qt.Edge.BottomEdge: Qt.CursorShape.SizeBDiagCursor,
            Qt.Edge.LeftEdge: Qt.CursorShape.SizeHorCursor,
            Qt.Edge.RightEdge: Qt.CursorShape.SizeHorCursor,
            Qt.Edge.TopEdge: Qt.CursorShape.SizeVerCursor,
            Qt.Edge.BottomEdge: Qt.CursorShape.SizeVerCursor,
        }
        shape = shapes.get(edges)
        if shape is None:
            self.unsetCursor()
        else:
            self.setCursor(shape)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        """Put the pointer back to its usual shape once it leaves the window.

        :param event: the leaving
        """
        self.unsetCursor()
        super().leaveEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        """Drop the row highlight as the window goes away, so it does not come back with a stale one.

        :param event: the hiding
        """
        self.highlighted_urls, self.anchor_url = set(), None
        self.previewing = False
        super().hideEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        """Draw the background: rounded, see-through and shadowed where the desktop composites, else a border.

        :param event: what needs painting
        """
        super().paintEvent(event)
        painter = QPainter(self)
        if not self.translucent:
            painter.setPen(self.palette().mid().color())
            painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
            painter.end()
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        inner = self.rect().adjusted(self.shadow, self.shadow, -self.shadow - 1, -self.shadow - 1)
        shade = QColor(0, 0, 0)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for step in range(self.shadow, 0, -1):
            shade.setAlpha(int(SHADOW_ALPHA * (1 - step / SHADOW) ** 2))
            painter.setPen(shade)
            painter.drawRoundedRect(inner.adjusted(-step, -step, step, step), CORNER + step, CORNER + step)
        ground = self.ground()
        ground.setAlpha(round(255 * self.opacity / 100))
        painter.setBrush(ground)
        if self.blur.kind == "dwm":
            # Windows rounds and borders the window itself, and clips the tint to its corners.
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRect(self.rect())
        else:
            painter.setPen(self.palette().mid().color())
            painter.drawRoundedRect(inner, CORNER, CORNER)
        ground.setAlpha(table_overlay_alpha(self.opacity, TABLE_OPACITY_OFFSET))
        painter.setBrush(ground)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(self.table.geometry(), TABLE_CORNER, TABLE_CORNER)
        painter.end()

    def event(self, event: QEvent) -> bool:
        """Hide the window when focus moves elsewhere, once it has settled after appearing.

        A frameless window has no other way to detect a click elsewhere, since any click takes focus. A loss in
        the first moments, or during a desktop-driven drag (some desktops hold activation throughout), is ignored.
        :param event: any event the window receives
        """
        if event.type() == QEvent.Type.WindowActivate:
            self.desktop_dragging = False
        # isVisible() first: events arrive while the window is still being built, before it has a show time.
        deactivated = event.type() == QEvent.Type.WindowDeactivate and self.isVisible()
        # A menu of this application's own, popped up from the window, is not somebody clicking elsewhere.
        if deactivated and self.settled() and not self.desktop_dragging and QApplication.activePopupWidget() is None:
            logger.debug("focus moved elsewhere; hiding the window")
            self.hide()
            self.dismissed_at = time.monotonic()
        return super().event(event)

    def settled(self) -> bool:
        """Return whether the window has been up long enough for a loss of focus to be the user's doing."""
        return time.monotonic() - self.shown_at >= FOCUS_SETTLE_SECONDS

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Clear a search on Escape, or put the window away when there is none. Every other key is the table's.

        :param event: the key press
        """
        if event.key() == Qt.Key.Key_Escape:
            if self.search.hasFocus() and self.search.text():
                self.search.clear()
            else:
                self.hide()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        """Hide rather than close, keeping the window loaded so the next showing is immediate.

        :param event: the close request, which is refused
        """
        event.ignore()
        self.hide()
