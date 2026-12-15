"""The changes window, exercised on a real ``ChangesWindow`` under ``pytest-qt``.

Everything here goes through a Qt signal, an event or a public method rather than reaching past them, so a binding
that stops firing shows up as a failure here rather than as a control that silently does nothing.
"""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, QSettings, Qt
from PySide6.QtWidgets import QApplication, QFrame, QMenu
from pytestqt.qtbot import QtBot

from gh_tray import config, environment, local_review, popup, theme, window


def row(
    number: str = "#7",
    seen: bool = False,
    role: str = "",
    status: str = "",
    reviewed: bool = False,
    at: str = "2026-01-02T00:00:00.000000Z",
) -> popup.Row:
    """Build one row of the table."""
    return popup.Row(
        label="Checks broke",
        repo="acme/widget",
        number=number,
        title="Add a widget",
        who="someone",
        when="just now",
        url=f"https://example.test/{number.lstrip('#')}",
        colour=popup.URGENT,
        at=at,
        seen=seen,
        role=role,
        status=status,
        reviewed=reviewed,
    )


# Two rows, the first stamped later than the second, so the default newest-first sort is deterministic: "#7" leads.
ROWS = [
    row("#7", role="author", at="2026-01-02T00:00:00.000000Z"),
    row("#8", seen=True, role="reviewer", at="2026-01-01T00:00:00.000000Z"),
]


class WindowBuilder:
    """Builds ``ChangesWindow`` instances against one shared layout store, recording what each one does.

    Every window built through one instance shares the same layout file, so a test proving that one window's
    remembered size is picked up by another can build a second window and see it.
    """

    def __init__(self, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, layout_path: Path) -> None:
        """:param layout_path: where every window this builds keeps its remembered sizes."""
        self._qtbot = qtbot
        self._monkeypatch = monkeypatch
        self._layout_path = layout_path
        self.opened: list[str] = []
        self.seen_marks: list[tuple[popup.Row, bool]] = []
        monkeypatch.setattr(window.webbrowser, "open", self.opened.append)
        monkeypatch.setattr(window, "blur_behind", lambda _window, _radius: window.Blur())
        monkeypatch.setattr(window, "remember_row_seen", lambda entry, seen: self.seen_marks.append((entry, seen)))

    def __call__(self, rows: list[popup.Row] | None = None, rows_in_view: int | None = None) -> window.ChangesWindow:
        """Build one window, showing the given rows or the default two.

        :param rows: the rows to show, defaulting to :data:`ROWS`
        :param rows_in_view: how many rows the window is sized around, defaulting to all of them
        """
        chosen = list(rows if rows is not None else ROWS)
        self._monkeypatch.setattr(window, "rows_to_show", lambda *_args: list(chosen))
        self._monkeypatch.setattr(
            window, "load_config", lambda: {"popup_rows": rows_in_view or len(chosen), "max_age_days": 0}
        )
        settings = QSettings(str(self._layout_path), QSettings.Format.IniFormat)
        view = window.ChangesWindow(chosen, layout=settings)
        self._qtbot.addWidget(view)
        return view


@pytest.fixture
def build_window(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> WindowBuilder:
    """Return a builder for ``ChangesWindow`` instances sharing one temporary layout store."""
    return WindowBuilder(qtbot, monkeypatch, tmp_path / "layout.ini")


@pytest.fixture
def view(build_window):
    """Return a window built against the default two rows."""
    return build_window()


def cell_centre(view: window.ChangesWindow, row_index: int, column: int = 0) -> QPoint:
    """Return the middle of one cell, in the table viewport's own coordinates."""
    return view.table.visualRect(view.table.model().index(row_index, column)).center()


def test_escape_hides_the_window(view, qtbot):
    view.show()
    qtbot.keyClick(view, Qt.Key.Key_Escape)
    assert not view.isVisible()


def settle(view: window.ChangesWindow) -> None:
    """Show the window and age it past its settling time, so a loss of focus counts as the user's doing."""
    view.show()
    view.shown_at = time.monotonic() - window.FOCUS_SETTLE_SECONDS


def test_losing_the_focus_once_settled_puts_the_window_away(view, qapp):
    settle(view)
    qapp.sendEvent(view, QEvent(QEvent.Type.WindowDeactivate))
    assert not view.isVisible()


def test_a_desktop_drag_survives_losing_the_activation(view, qapp):
    # Some desktops, GNOME among them, take the activation for the whole of a move or resize they do on the
    # window's behalf, and hiding on that loss took the window away the moment an edge was dragged.
    settle(view)
    view.desktop_dragging = True
    qapp.sendEvent(view, QEvent(QEvent.Type.WindowDeactivate))
    assert view.isVisible(), "losing the activation to the desktop's own drag must not put the window away"
    qapp.sendEvent(view, QEvent(QEvent.Type.WindowActivate))
    qapp.sendEvent(view, QEvent(QEvent.Type.WindowDeactivate))
    assert not view.isVisible(), "a loss of focus after the drag is the user's doing again"


def test_a_refused_desktop_resize_leaves_the_dismissal_armed(view):
    # The offscreen platform refuses to resize on the application's behalf, as a desktop without the protocol does.
    settle(view)
    view.start_system_resize(Qt.Edge.RightEdge)
    assert not view.desktop_dragging


def test_close_hides_rather_than_destroys(view):
    view.show()
    view.close()
    assert not view.isVisible()
    # A destroyed widget raises on any further access; this only survives if it was merely hidden.
    assert view.table.rowCount() == len(ROWS)
    view.show()
    assert view.isVisible()


def test_a_double_click_on_a_row_opens_its_url_and_hides(view, qtbot, build_window):
    view.show()
    url = view.entries[0].url
    # The table opens a row only on a double click that follows a press on the same row, as a real one does.
    qtbot.mouseClick(view.table.viewport(), Qt.MouseButton.LeftButton, pos=cell_centre(view, 0))
    qtbot.mouseDClick(view.table.viewport(), Qt.MouseButton.LeftButton, pos=cell_centre(view, 0))
    assert build_window.opened == [url]
    assert not view.isVisible()


def test_a_single_click_highlights_the_row_and_opens_nothing_and_hiding_drops_the_highlight(view, qtbot, build_window):
    view.show()
    qtbot.mouseClick(view.table.viewport(), Qt.MouseButton.LeftButton, pos=cell_centre(view, 0))
    assert build_window.opened == []
    assert view.isVisible()
    assert view.highlighted_urls == {view.entries[0].url}
    assert view.table.item(0, 0).background().color() != view.table.item(1, 0).background().color()
    view.hide()
    assert view.highlighted_urls == set()


def test_a_double_click_below_the_last_row_opens_nothing(view, qtbot, build_window):
    view.resize(900, 500)
    view.show()
    below = QPoint(10, view.table.viewport().height() - 2)
    qtbot.mouseClick(view.table.viewport(), Qt.MouseButton.LeftButton, pos=below)
    qtbot.mouseDClick(view.table.viewport(), Qt.MouseButton.LeftButton, pos=below)
    assert build_window.opened == []
    assert view.isVisible()


def right_click_menu(view: window.ChangesWindow, qtbot: QtBot, row_index: int) -> QMenu:
    """Right-click a row and return the menu that opens."""
    qtbot.mouseClick(view.table.viewport(), Qt.MouseButton.RightButton, pos=cell_centre(view, row_index))
    menu = QApplication.activePopupWidget()
    assert isinstance(menu, QMenu), "a right click on a row should open its menu"
    return menu


def choose(menu: QMenu, text: str) -> None:
    """Pick one entry of a menu, and close the menu as a click on the entry would."""
    next(action for action in menu.actions() if action.text() == text).trigger()
    menu.close()


def test_a_right_click_offers_marking_a_row_seen_then_unseen_and_the_title_count_follows(view, qtbot):
    view.show()
    assert view.windowTitle().endswith("1 notification")
    choose(right_click_menu(view, qtbot, 0), "Mark seen")
    assert view.entries[0].seen is True
    assert view.windowTitle().endswith("nothing to do")
    choose(right_click_menu(view, qtbot, 0), "Mark unseen")
    assert view.entries[0].seen is False
    assert view.windowTitle().endswith("1 notification")


def test_marking_is_remembered_through_remember_row_seen(view, qtbot, build_window):
    view.show()
    choose(right_click_menu(view, qtbot, 0), "Mark seen")
    marked_row, seen = build_window.seen_marks[-1]
    assert (marked_row.url, seen) == (view.entries[0].url, True)


def click(view: window.ChangesWindow, qtbot: QtBot, row_index: int, modifier: Qt.KeyboardModifier) -> None:
    """Left-click a row with a modifier key held."""
    qtbot.mouseClick(view.table.viewport(), Qt.MouseButton.LeftButton, modifier, cell_centre(view, row_index))


@pytest.mark.parametrize("modifier", [Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.ShiftModifier])
def test_a_right_click_copies_the_url_of_every_highlighted_row_in_table_order(build_window, qtbot, modifier):
    view = build_window([*ROWS, row("#9", at="2026-01-03T00:00:00.000000Z")])
    view.show()
    urls = [entry.url for entry in view.entries]
    # Clicked last row first, so the copied order is shown to be the table's rather than the clicks'.
    click(view, qtbot, 2, Qt.KeyboardModifier.NoModifier)
    click(view, qtbot, 0, modifier)
    wanted = urls if modifier == Qt.KeyboardModifier.ShiftModifier else [urls[0], urls[2]]
    choose(right_click_menu(view, qtbot, 0), f"Copy {len(wanted)} URLs")
    assert QApplication.clipboard().text() == "\n".join(wanted)


def test_a_right_click_outside_the_highlighted_rows_copies_only_the_row_under_it(view, qtbot):
    view.show()
    click(view, qtbot, 0, Qt.KeyboardModifier.NoModifier)
    choose(right_click_menu(view, qtbot, 1), "Copy URL")
    assert QApplication.clipboard().text() == view.entries[1].url
    assert view.highlighted_urls == {view.entries[1].url}


def test_review_in_the_default_ide_is_named_after_it_and_the_others_sit_in_a_submenu_for_a_pull_request_only(
    build_window, qtbot, monkeypatch
):
    page = "https://github.com/acme/widget/pull/7"
    view = build_window([replace(ROWS[0], url=page, account="work"), ROWS[1]])
    monkeypatch.setattr(window, "load_config", lambda: {config.IDE_COMMAND_KEY: environment.DEFAULT_IDE_COMMAND})
    view.show()
    offered = {action.text(): action.isEnabled() for action in view.row_menu(view.entries[1]).actions()}
    assert offered == {
        "Mark unseen": True,
        "Open on GitHub": True,
        "Copy URL": False,
        "Review in VS Code": False,
        "Review in other IDE": False,
        "Open worktree dir": False,
        "Remove local worktree": False,
        "Remove all local worktrees": False,
    }
    menu = right_click_menu(view, qtbot, 0)
    others = menu.findChild(QMenu)
    assert others is not None, "the other IDEs should sit in a submenu"
    assert [action.text() for action in others.actions()] == ["PyCharm", "IntelliJ IDEA", "WebStorm"]
    with qtbot.waitSignal(view.review_asked) as asked:
        choose(others, "PyCharm")
    menu.close()
    assert asked.args == [page, dict(environment.ide_presets())["PyCharm"], "work"]
    view.show()
    with qtbot.waitSignal(view.review_asked) as asked:
        choose(right_click_menu(view, qtbot, 0), "Review in VS Code")
    assert asked.args == [page, environment.DEFAULT_IDE_COMMAND, "work"]
    assert not view.isVisible()


def test_a_typed_ide_command_is_named_by_the_command_itself():
    assert window.ide_name("subl --new-window {folder}") == "subl --new-window"


def make_review_worktree(checkout_folder: Path, name: str) -> None:
    """Lay out a review worktree as git does: a .git file pointing at a git folder, whose HEAD names the branch."""
    gitdir = checkout_folder / f"{name}-gitdir"
    gitdir.mkdir()
    (gitdir / "HEAD").write_text(f"ref: refs/heads/{name}\n", encoding="utf-8")
    (checkout_folder / local_review.WORKTREES_FOLDER / name).mkdir(parents=True)
    (checkout_folder / local_review.WORKTREES_FOLDER / name / ".git").write_text(
        f"gitdir: {gitdir}\n", encoding="utf-8"
    )


def test_the_worktree_column_ticks_a_pull_request_until_its_worktree_folder_is_really_gone(
    build_window, monkeypatch, tmp_path
):
    view = build_window([replace(ROWS[0], url="https://github.com/acme/widget/pull/7")])
    monkeypatch.setattr(window, "load_config", lambda: {config.CHECKOUT_FOLDER_KEY: str(tmp_path)})

    def ticked() -> bool:
        view.refresh_worktrees()
        return view.table.item(0, window.column_of("wt")).text() == window.WORKTREE_MARK

    assert not ticked()
    make_review_worktree(tmp_path, "widget-pr7")
    assert ticked()
    # A removal that fails part way, as on Windows when an IDE holds the folder, takes the .git file but not the folder.
    (tmp_path / local_review.WORKTREES_FOLDER / "widget-pr7" / ".git").unlink()
    assert ticked()
    (tmp_path / local_review.WORKTREES_FOLDER / "widget-pr7").rmdir()
    assert not ticked()


def test_a_column_is_never_narrower_than_its_heading_even_when_dragged_narrower(build_window, tmp_path):
    remembered = QSettings(str(tmp_path / "layout.ini"), QSettings.Format.IniFormat)
    remembered.setValue(window.COLUMN_KEY.format("wt"), 1.0)
    remembered.sync()
    view = build_window()
    assert view.table.columnWidth(window.column_of("wt")) == view.heading_width("WTree")


def test_opening_and_removing_worktrees_is_offered_once_a_review_has_made_one(
    build_window, qtbot, monkeypatch, tmp_path
):
    page = "https://github.com/acme/widget/pull/7"
    view = build_window([replace(ROWS[0], url=page)])
    monkeypatch.setattr(window, "load_config", lambda: {config.CHECKOUT_FOLDER_KEY: str(tmp_path)})
    shown = []
    monkeypatch.setattr(window.QDesktopServices, "openUrl", lambda url: shown.append(Path(url.toLocalFile())) or True)
    offered = {action.text(): action.isEnabled() for action in view.row_menu(view.entries[0]).actions()}
    assert [offered[text] for text in ("Open worktree dir", "Remove local worktree", "Remove all local worktrees")] == [
        False,
        False,
        False,
    ]
    make_review_worktree(tmp_path, "widget-pr7")
    view.show()
    choose(right_click_menu(view, qtbot, 0), "Open worktree dir")
    assert shown == [tmp_path / local_review.WORKTREES_FOLDER / "widget-pr7"]
    view.show()
    with qtbot.waitSignal(view.remove_asked) as asked:
        choose(right_click_menu(view, qtbot, 0), "Remove local worktree")
    assert asked.args == [page]
    with qtbot.waitSignal(view.remove_all_asked):
        choose(right_click_menu(view, qtbot, 0), "Remove all local worktrees")


def test_a_heading_click_sorts_and_a_second_click_reverses(view):
    view.table.horizontalHeader().sectionClicked.emit(window.column_of("pr"))
    assert [entry.number for entry in view.entries] == ["#7", "#8"]
    assert view.table.horizontalHeader().sortIndicatorSection() == window.column_of("pr")
    view.table.horizontalHeader().sectionClicked.emit(window.column_of("pr"))
    assert [entry.number for entry in view.entries] == ["#8", "#7"]


def test_quick_filters_narrow_rows_and_switching_filters_keeps_a_mark(view):
    view.chips["author"].click()
    assert [entry.number for entry in view.entries] == ["#7"]
    view.set_seen(0, True)
    view.chips["all"].click()
    assert next(entry.seen for entry in view.entries if entry.number == "#7") is True


def test_show_closed_toggles_finished_rows(build_window):
    finished = row("#9", role="mention", status="merged", at="2026-01-03T00:00:00.000000Z")
    view = build_window([*ROWS, finished])
    assert [entry.number for entry in view.entries] == ["#7", "#8"]
    view.closed_chip.setChecked(True)
    assert "#9" in [entry.number for entry in view.entries]
    view.closed_chip.setChecked(False)
    assert [entry.number for entry in view.entries] == ["#7", "#8"]


def test_show_reviewed_toggles_rows_the_user_has_reviewed(build_window):
    reviewed = row("#9", role="reviewer", reviewed=True, at="2026-01-03T00:00:00.000000Z")
    view = build_window([*ROWS, reviewed])
    assert [entry.number for entry in view.entries] == ["#7", "#8"]
    view.reviewed_chip.setChecked(True)
    assert [entry.number for entry in view.entries] == ["#9", "#7", "#8"]
    view.reviewed_chip.setChecked(False)
    assert [entry.number for entry in view.entries] == ["#7", "#8"]


def test_rows_beyond_the_setting_stay_in_the_table_and_scroll_rather_than_grow_the_window(build_window):
    many = [row(f"#{n}", at=f"2026-01-{n + 1:02d}T00:00:00.000000Z") for n in range(6)]
    view = build_window(many, rows_in_view=2)
    assert len(view.entries) == 6
    assert view.table_height() == build_window(many[:2]).table_height()


def test_a_dragged_column_width_is_remembered_and_used_by_a_fresh_window(build_window):
    first = build_window()
    first.show()
    column = window.column_of("repo")
    first.table.horizontalHeader().resizeSection(column, 260)
    assert first.remembered(window.COLUMN_KEY.format("repo")) > 0
    first.layout_store.sync()
    second = build_window()
    assert second.table.columnWidth(column) == 260


def test_a_user_resize_is_remembered_but_show_bys_own_width_is_not(view, qapp):
    # Widths are remembered in characters of the window's font rather than in pixels, so they come out the same
    # size on a display drawing at another scale; the round trip through characters() is what a fresh window uses.
    view.show_by(QPoint(400, 400))
    qapp.processEvents()
    assert view.remembered(window.WIDTH_KEY) == 0
    view.resize(view.width() + 40, view.height())
    assert view.characters(view.remembered(window.WIDTH_KEY)) == view.width()


def test_a_window_with_few_rows_is_snug(view, qapp):
    usable = view.usable_screen(QPoint(0, 0))
    view.show_by(QPoint(usable.right() - 10, usable.bottom() - 10))
    qapp.processEvents()
    assert view.height() == view.wanted_height(usable)
    assert view.height() < int(usable.height() * window.TALLEST_SHARE_OF_SCREEN)


def test_many_rows_are_capped_at_the_ceiling(build_window, qapp):
    view = build_window([row(f"#{n}", at=f"2026-01-{(n % 28) + 1:02d}T00:00:00.000000Z") for n in range(60)])
    usable = view.usable_screen(QPoint(0, 0))
    view.show_by(QPoint(usable.right() - 10, usable.bottom() - 10))
    qapp.processEvents()
    assert view.height() <= int(usable.height() * window.TALLEST_SHARE_OF_SCREEN)


def test_show_by_places_the_window_above_left_of_the_point_and_on_the_screen(view, qapp):
    # The button strip's own minimum width can exceed a small offscreen screen, so the window is held to the screen's
    # left and top edges first, and to its right and bottom edges as far as its size allows. The width and height are
    # the ones show_by asks for, since the toolkit may hold the window to its floor.
    usable = view.usable_screen(QPoint(0, 0))
    spot = QPoint(usable.left() + 700, usable.top() + 400)
    width, height = view.wanted_width(usable), view.wanted_height(usable)
    expected_left = max(
        usable.left() + window.EDGE_MARGIN,
        min(spot.x() - width + window.POINTER_OFFSET, usable.right() - width - window.EDGE_MARGIN),
    )
    expected_top = max(
        usable.top() + window.EDGE_MARGIN,
        min(spot.y() - height - window.POINTER_GAP, usable.bottom() - height - window.EDGE_MARGIN),
    )
    view.show_by(spot)
    qapp.processEvents()
    assert (view.geometry().x(), view.geometry().y()) == (expected_left, expected_top)
    assert view.geometry().height() == height


def test_refit_height_after_a_filter_change_keeps_the_bottom_edge(build_window, qapp):
    view = build_window([*ROWS, row("#9", role="mention", at="2026-01-03T00:00:00.000000Z")])
    usable = view.usable_screen(QPoint(0, 0))
    view.show_by(QPoint(usable.right() - 10, usable.bottom() - 10))
    qapp.processEvents()
    bottom = view.geometry().bottom()
    view.chips["author"].click()
    qapp.processEvents()
    assert view.geometry().bottom() == bottom


def test_a_dragged_window_keeps_its_size_through_a_toggle_and_the_next_showing(build_window, qapp):
    view = build_window([*ROWS, row("#9", status="merged", at="2026-01-03T00:00:00.000000Z")])
    usable = view.usable_screen(QPoint(0, 0))
    view.show_by(QPoint(usable.right() - 10, usable.bottom() - 10))
    qapp.processEvents()
    view.resize(view.width(), view.height() + 120)
    dragged = view.geometry()
    view.closed_chip.setChecked(True)
    qapp.processEvents()
    assert view.geometry() == dragged
    view.hide()
    view.show_by(QPoint(usable.right() - 10, usable.bottom() - 10))
    qapp.processEvents()
    view.closed_chip.setChecked(False)
    qapp.processEvents()
    assert view.size() == dragged.size()


def test_a_window_dragged_elsewhere_opens_there_rather_than_by_the_click(view, qapp):
    usable = view.usable_screen(QPoint(0, 0))
    by_the_tray = QPoint(usable.right() - 10, usable.bottom() - 10)
    view.show_by(by_the_tray)
    qapp.processEvents()
    assert view.remembered_position() is None, "show_by's own placing is not the user's"
    # The offscreen platform refuses to move the window on the application's behalf, so the drag is stood in for.
    view.desktop_dragging = True
    # Against the left edge, since the offscreen screen is narrower than the window and holds it there anyway.
    dropped = QPoint(usable.left() + window.EDGE_MARGIN, usable.top() + 80)
    view.move(dropped)
    qapp.processEvents()
    view.hide()
    view.show_by(by_the_tray)
    qapp.processEvents()
    assert view.geometry().topLeft() == dropped


def test_resetting_the_layout_brings_back_the_default_place_size_and_columns(build_window, qapp):
    view = build_window()
    usable = view.usable_screen(QPoint(0, 0))
    by_the_tray = QPoint(usable.right() - 10, usable.bottom() - 10)
    repo = window.column_of("repo")
    # A window that is never shown keeps its columns as stated, rather than squeezed onto the small offscreen screen.
    default_repo = build_window().table.columnWidth(repo)
    view.show_by(by_the_tray)
    qapp.processEvents()
    default_place = view.geometry()
    view.table.horizontalHeader().resizeSection(repo, view.table.columnWidth(repo) + 80)
    view.resize(view.width() + 40, view.height() + 60)
    view.desktop_dragging = True
    view.move(usable.left() + window.EDGE_MARGIN, usable.top() + 80)
    qapp.processEvents()
    view.reset_layout()
    view.hide()
    view.show_by(by_the_tray)
    qapp.processEvents()
    assert view.geometry() == default_place
    view.layout_store.sync()
    assert build_window().table.columnWidth(repo) == default_repo


def test_refresh_emits_refresh_asked_and_disables_the_button(view, qtbot):
    with qtbot.waitSignal(view.refresh_asked, timeout=1000):
        view.refresh()
    assert view.refresh_button.isEnabled() is False
    assert view.refresh_button.text() == "Refreshing"


def test_on_polled_restores_the_button_and_hint_after_a_refresh(view):
    view.refresh()
    view.on_polled(True)
    assert view.refresh_button.isEnabled() is True
    assert view.refresh_button.text() == "Refresh"
    assert view.hint.text() == "Up to date."


def test_toggle_shows_then_hides(view, qapp):
    assert not view.isVisible()
    view.toggle(QPoint(100, 100))
    qapp.processEvents()
    assert view.isVisible()
    view.toggle(QPoint(100, 100))
    assert not view.isVisible()


def test_on_scheme_changed_repaints_without_error(view):
    view.on_scheme_changed()
    assert view.inks is not None


def test_rows_from_the_same_organisation_or_repository_share_a_colour(build_window, qapp):
    # Both unseen, since a row already seen is dimmed and so drawn a shade apart.
    view = build_window([row("#7", role="author"), row("#8", role="reviewer")])
    view.show_by(QPoint(400, 400))
    qapp.processEvents()
    org, repo = window.column_of("org"), window.column_of("repo")
    first, second = view.entries[0], view.entries[1]
    assert first.repo.split("/")[0] == second.repo.split("/")[0]
    assert view.table.item(0, org).foreground().color() == view.table.item(1, org).foreground().color()
    owner = first.repo.split("/")[0]
    assert view.table.item(0, org).foreground().color().name() == theme.ink(view.inks, popup.name_colour(owner))
    assert view.table.item(0, repo).foreground().color().name() == theme.ink(view.inks, popup.name_colour(first.repo))


def test_a_composited_desktop_gets_a_see_through_window_with_a_shadow_margin(view):
    assert view.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    # The table shows the same background: nothing solid under the rows or the headings, and no frame around them.
    assert not view.table.viewport().autoFillBackground()
    assert not view.table.horizontalHeader().viewport().autoFillBackground()
    assert view.table.frameShape() == QFrame.Shape.NoFrame
    assert view.frame_margin() == window.GRIP + window.SHADOW
    assert view.edges_at(QPoint(window.GRIP + 2, 100)) == Qt.Edge.LeftEdge
    assert view.opacity == config.PLAIN_OPACITY
    view.set_opacity(70)
    assert view.opacity == 70
    view.set_opacity(None)
    assert view.opacity == config.PLAIN_OPACITY


def test_the_table_sits_on_a_ground_a_few_points_more_solid_than_the_window(view, qapp):
    view.set_opacity(60)
    view.resize(900, 500)
    view.show()
    qapp.processEvents()
    image = view.grab().toImage()
    margin = image.pixelColor(view.frame_margin() + 2, view.frame_margin() + 2).alpha()
    # Sampled below the last row, where no text can land on the pixel whatever the platform's fonts do.
    below = QPoint(10, view.table.viewport().height() - 2)
    table = image.pixelColor(view.table.viewport().mapTo(view, below)).alpha()
    assert margin == round(255 * 60 / 100)
    assert abs(table - round(255 * (60 + window.TABLE_OPACITY_OFFSET) / 100)) <= 1


def test_the_table_overlay_reaches_the_offset_and_stops_at_solid():
    assert window.table_overlay_alpha(0, 15) == round(255 * 0.15)
    assert window.table_overlay_alpha(80, 15) == round(255 * 0.75)
    assert window.table_overlay_alpha(90, 15) == 255
    assert window.table_overlay_alpha(100, 15) == 0


def test_a_finished_row_and_the_clicked_row_are_washed_not_painted_solid(build_window, qtbot):
    view = build_window([row("#9", status="merged"), row("#7")])
    view.closed_chip.setChecked(True)
    finished = view.table.item(0, 0).background().color()
    assert finished.name() == theme.ink(view.inks, popup.STATUS_COLOURS["merged"])
    assert 0 < finished.alpha() < 255
    qtbot.mouseClick(view.table.viewport(), Qt.MouseButton.LeftButton, pos=cell_centre(view, 1))
    clicked = view.table.item(1, 0).background().color()
    assert clicked.name() == view.table.palette().highlight().color().name()
    assert 0 < clicked.alpha() < 255


def test_a_reviewed_row_is_washed_in_the_reviewer_ink(build_window):
    view = build_window([row("#9", reviewed=True)])
    view.reviewed_chip.setChecked(True)
    washed = view.table.item(0, 0).background().color()
    assert washed.name() == theme.ink(view.inks, popup.REVIEWED_COLOUR)
    assert 0 < washed.alpha() < 255


def test_show_below_puts_the_window_under_another_without_the_focus_and_hiding_ends_the_preview(view):
    view.show_below(QRect(100, 100, 300, 200))
    assert view.isVisible() and view.previewing
    assert view.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert view.geometry().top() >= 300
    view.hide()
    assert not view.previewing


def test_a_desktop_that_blurs_behind_the_window_supplies_the_shadow_and_gets_a_lower_default(build_window, monkeypatch):
    monkeypatch.setattr(window, "blur_behind", lambda _window, _radius: window.Blur("cocoa"))
    switched: list[bool] = []
    monkeypatch.setattr(window, "show_blur", lambda _window, _blur, shown: switched.append(shown))
    view = build_window()
    assert view.blur.kind == "cocoa" and view.blurred()
    assert view.shadow == 0
    assert view.frame_margin() == window.GRIP
    assert view.opacity == config.BLURRED_OPACITY
    view.set_blur(False)
    assert switched == [True, False]
    assert not view.blurred() and view.opacity == config.PLAIN_OPACITY


def test_a_desktop_without_compositing_keeps_the_square_solid_window(build_window, monkeypatch):
    monkeypatch.setattr(window, "compositing_available", lambda: False)
    view = build_window()
    assert not view.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    assert view.frame_margin() == window.GRIP
    assert view.edges_at(QPoint(window.GRIP + 2, 100)) == Qt.Edge(0)
