"""bdpack GUI — theme and typography.

A corporate, calm forensic-tool look: navy sidebar (same tone as the logo),
light grey work area, white cards, a single accent colour (the blue of the logo).
A fixed light palette is used regardless of the system light/dark theme, so on
dark-themed Windows input fields and cards do not blend together.
"""
from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QStyleFactory

# --- colours -------------------------------------------------------------
ACCENT = "#2f6fdb"
ACCENT_HOVER = "#2a63c4"
ACCENT_PRESS = "#2456ab"
ACCENT_SOFT = "rgba(47,111,219,0.10)"
OK = "#1f8f5f"
BAD = "#c8433d"
WARN = "#b7800f"
INFO = "#2f6fdb"

NAVY = "#111c30"          # sidebar (logo background)
NAVY_2 = "#18263f"
NAVY_LINE = "rgba(255,255,255,0.07)"
SIDE_TEXT = "#c9d3e3"
SIDE_MUTED = "#7f8ca3"

BG = "#f3f5f9"            # work area
CARD = "#ffffff"
BORDER = "#e1e6ee"
BORDER_STRONG = "#cfd6e2"
TEXT = "#18202e"
MUTED = "#6a7385"
BG_SOFT = "#f6f8fb"

FONT_PX = 13
_ASSETS = (__import__("pathlib").Path(__file__).resolve().parents[2] / "assets").as_posix()
MONO = "Consolas, 'Cascadia Mono', monospace"


def stylesheet(dark: bool = False) -> str:  # noqa: ARG001 - fixed light theme
    return f"""
    QWidget {{ font-size: {FONT_PX}px; color: {TEXT}; }}
    QMainWindow, #root {{ background: {BG}; }}
    QStackedWidget > QWidget {{ background: {BG}; }}
    QScrollArea, QScrollArea > QWidget > QWidget {{ background: {BG}; border: none; }}
    QToolTip {{ background: {NAVY}; color: white; border: none; padding: 6px 8px; }}

    /* ---- sidebar ---- */
    #side {{ background: {NAVY}; border-right: 1px solid {NAVY_2}; }}
    #side QLabel {{ color: {SIDE_TEXT}; background: transparent; }}
    #brand {{ font-size: 17px; font-weight: 700; color: #ffffff; }}
    #brandSub {{ color: {SIDE_MUTED}; font-size: 10px; letter-spacing: 1.5px; }}
    #sideFoot {{ color: {SIDE_MUTED}; font-size: 10px; }}
    #side QComboBox#sideCombo {{ background: {NAVY_2}; color: {SIDE_TEXT}; border: 1px solid {NAVY_LINE};
                                 border-radius: 6px; padding: 3px 24px 3px 8px; font-size: 11px; }}
    #side QPushButton#sideButton {{ background: {NAVY_2}; color: {SIDE_TEXT};
                                    border: 1px solid {NAVY_LINE}; border-radius: 6px;
                                    padding: 4px 8px; font-size: 11px; }}
    #side QPushButton#sideButton:hover {{ background: rgba(255,255,255,0.08); }}
    #side QCheckBox#sideCheck {{ color: {SIDE_MUTED}; font-size: 10px; background: transparent; }}
    #updateBar {{ background: #e8f0fd; border-bottom: 1px solid #c9dafb; }}
    #updateText {{ color: #1d3f86; font-weight: 600; }}
    #sideSep {{ background: {NAVY_LINE}; max-height: 1px; min-height: 1px; border: none; }}
    #nav {{ border: none; background: transparent; outline: 0; }}
    #nav::item {{ padding: 9px 12px; border-radius: 8px; margin: 2px 0px;
                  color: {SIDE_TEXT}; border-left: 3px solid transparent; }}
    #nav::item:hover {{ background: rgba(255,255,255,0.05); }}
    #nav::item:selected {{ background: rgba(47,111,219,0.22); color: #ffffff;
                           font-weight: 600; border-left: 3px solid {ACCENT}; }}

    /* ---- top bar ---- */
    #top {{ background: {CARD}; border-bottom: 1px solid {BORDER}; }}
    #pageTitle {{ font-size: 19px; font-weight: 700; color: {TEXT}; }}
    #pageSub {{ font-size: 12px; color: {MUTED}; }}
    #chip {{ border: 1px solid {BORDER}; border-radius: 12px; padding: 4px 11px;
             color: {MUTED}; background: {BG_SOFT}; font-size: 12px; }}
    #chipAccent {{ border: 1px solid rgba(47,111,219,0.35); border-radius: 12px;
                   padding: 4px 11px; color: {ACCENT}; background: {ACCENT_SOFT};
                   font-size: 12px; font-weight: 600; }}

    /* ---- cards ---- */
    #card {{ border: 1px solid {BORDER}; border-radius: 12px; background: {CARD}; }}
    #card QLabel {{ background: transparent; }}
    #cardTitle {{ color: {MUTED}; font-size: 11px; font-weight: 700; letter-spacing: 1.1px; }}
    #rowLabel {{ color: {MUTED}; }}
    #statValue {{ font-weight: 650; color: {TEXT}; }}
    #mono {{ font-family: {MONO}; font-size: 11px; }}
    #hint {{ color: {MUTED}; font-size: 11.5px; }}
    #warnBox {{ border: 1px solid rgba(183,128,15,0.45); border-radius: 9px; padding: 9px 12px;
                background: rgba(183,128,15,0.07); font-size: 12px; color: #6d4c08; }}
    #badBox {{ border: 1px solid rgba(200,67,61,0.45); border-radius: 9px; padding: 9px 12px;
               background: rgba(200,67,61,0.06); font-size: 12px; color: #8a2a25; }}
    #infoBox {{ border: 1px solid rgba(47,111,219,0.30); border-radius: 9px; padding: 9px 12px;
                background: {ACCENT_SOFT}; font-size: 12px; color: #1d3f7a; }}

    /* ---- buttons ---- */
    QPushButton {{ padding: 8px 16px; border: 1px solid {BORDER_STRONG}; border-radius: 8px;
                   background: {CARD}; color: {TEXT}; font-weight: 500; }}
    QPushButton:hover {{ background: {BG_SOFT}; border-color: #b9c3d3; }}
    QPushButton:pressed {{ background: #e9edf4; }}
    QPushButton:disabled {{ color: #a3abb9; background: {BG_SOFT}; border-color: {BORDER}; }}
    QPushButton#primary {{ background: {ACCENT}; color: white; border: 1px solid {ACCENT};
                           font-weight: 650; padding: 9px 18px; }}
    QPushButton#primary:hover {{ background: {ACCENT_HOVER}; border-color: {ACCENT_HOVER}; }}
    QPushButton#primary:pressed {{ background: {ACCENT_PRESS}; }}
    QPushButton#primary:disabled {{ background: #9db7e6; border-color: #9db7e6; color: #eef3fb; }}
    QPushButton#danger {{ color: {BAD}; border-color: rgba(200,67,61,0.45); }}
    QPushButton#danger:hover {{ background: rgba(200,67,61,0.07); }}
    QPushButton#danger:disabled {{ color: #c9a3a1; border-color: {BORDER}; background: {BG_SOFT}; }}

    /* ---- input fields ---- */
    QLineEdit, QComboBox, QSpinBox {{ border: 1px solid {BORDER_STRONG}; border-radius: 8px;
                                      padding: 7px 10px; background: {CARD}; color: {TEXT};
                                      selection-background-color: {ACCENT}; min-height: 18px; }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{ border: 1px solid {ACCENT}; }}
    QLineEdit:disabled, QComboBox:disabled {{ background: {BG_SOFT}; color: {MUTED}; }}
    QComboBox {{ padding-right: 30px; }}
    QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right;
                            width: 28px; border: none; background: transparent; }}
    QComboBox::down-arrow {{ image: url({_ASSETS}/chevron-down.svg); width: 12px; height: 12px; }}
    QSpinBox {{ padding-right: 26px; }}
    QSpinBox::up-button {{ subcontrol-origin: border; subcontrol-position: top right;
                           width: 24px; border: none; background: transparent; margin-top: 3px; }}
    QSpinBox::down-button {{ subcontrol-origin: border; subcontrol-position: bottom right;
                             width: 24px; border: none; background: transparent; margin-bottom: 3px; }}
    QSpinBox::up-arrow {{ image: url({_ASSETS}/chevron-up.svg); width: 11px; height: 11px; }}
    QSpinBox::down-arrow {{ image: url({_ASSETS}/chevron-down.svg); width: 11px; height: 11px; }}
    QComboBox QAbstractItemView {{ background: {CARD}; color: {TEXT}; border: 1px solid {BORDER};
                                   outline: 0; selection-background-color: {ACCENT};
                                   selection-color: #ffffff; padding: 4px; }}
    QComboBox QAbstractItemView::item {{ min-height: 26px; padding: 4px 8px; }}

    /* ---- tables ---- */
    QTableWidget {{ border: none; background: transparent; gridline-color: transparent;
                    alternate-background-color: {BG_SOFT}; }}
    QTableWidget::item {{ padding: 6px 6px; border-bottom: 1px solid #eef1f6; }}
    QHeaderView {{ background: transparent; }}
    QHeaderView::section {{ border: none; border-bottom: 1px solid {BORDER};
                            padding: 7px 6px; background: transparent;
                            color: {MUTED}; font-size: 11px; font-weight: 700;
                            letter-spacing: 0.4px; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: #cdd4df; border-radius: 4px; min-height: 30px; }}
    QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
    QScrollBar::handle:horizontal {{ background: #cdd4df; border-radius: 3px; min-width: 30px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

    /* ---- progress ---- */
    QProgressBar {{ border: none; border-radius: 4px; background: #e8ecf3;
                    text-align: center; max-height: 8px; }}
    QProgressBar::chunk {{ border-radius: 4px; background: {ACCENT}; }}
    QProgressBar#big {{ max-height: 14px; border-radius: 7px; }}
    QProgressBar#big::chunk {{ border-radius: 7px;
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #3d7ff0, stop:1 {ACCENT}); }}
    QProgressBar#ok::chunk {{ background: {OK}; }}
    #dotOk {{ color: {OK}; font-weight: 700; font-size: 14px; }}
    #dotRun {{ color: {ACCENT}; font-weight: 700; font-size: 14px; }}
    #dotIdle {{ color: #b4bccb; font-size: 14px; }}
    #bigPct {{ font-size: 32px; font-weight: 750; color: {TEXT}; }}
    #bigEta {{ font-size: 15px; font-weight: 600; color: {TEXT}; }}
    #stageName {{ font-weight: 650; }}
    #logView {{ font-family: {MONO}; font-size: 11px; color: #39445a; background: {BG_SOFT};
                border: 1px solid {BORDER}; border-radius: 8px; padding: 8px 10px; }}
    """


def _palette() -> QPalette:
    p = QPalette()
    for role, col in (
        (QPalette.Window, BG), (QPalette.WindowText, TEXT), (QPalette.Base, CARD),
        (QPalette.AlternateBase, BG_SOFT), (QPalette.Text, TEXT), (QPalette.Button, CARD),
        (QPalette.ButtonText, TEXT), (QPalette.Highlight, ACCENT),
        (QPalette.HighlightedText, "#ffffff"), (QPalette.ToolTipBase, NAVY),
        (QPalette.ToolTipText, "#ffffff"), (QPalette.PlaceholderText, "#98a1b2"),
        (QPalette.Mid, MUTED),
    ):
        p.setColor(role, QColor(col))
    return p


def is_dark(app: QApplication) -> bool:  # backward compatibility
    return False


def apply(app: QApplication) -> None:
    fusion = QStyleFactory.create("Fusion")
    if fusion is not None:
        app.setStyle(fusion)
    app.setPalette(_palette())
    app.setFont(QFont("Segoe UI", 9))
    app.setStyleSheet(stylesheet())
