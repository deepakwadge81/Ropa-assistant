ACCENT = "#1F4E79"
ACCENT_LIGHT = "#E8F0F8"
QSS = f"""
* {{ font-family: 'Segoe UI', Arial, sans-serif; font-size: 10pt; color: #1F2933; }}
QMainWindow, QWidget#page {{ background: #F5F7FA; }}
QWidget#sidebar {{ background: {ACCENT}; }}
QLabel#brand {{ color: white; font-size: 14pt; font-weight: 600; padding: 18px 16px 4px 16px; }}
QLabel#brandsub {{ color: #C9D8E8; font-size: 8.5pt; padding: 0 16px 14px 16px; }}
QListWidget#nav {{ background: transparent; border: none; outline: none; }}
QListWidget#nav::item {{ color: #DCE7F2; padding: 11px 16px; border-left: 3px solid transparent; }}
QListWidget#nav::item:selected {{ background: rgba(255,255,255,0.12); color: white; border-left: 3px solid #F2C94C; }}
QListWidget#nav::item:hover {{ background: rgba(255,255,255,0.07); }}
QLabel#h1 {{ font-size: 16pt; font-weight: 600; color: {ACCENT}; }}
QLabel#h2 {{ font-size: 11.5pt; font-weight: 600; color: #243B53; }}
QLabel#muted {{ color: #627D98; }}
QFrame#card {{ background: white; border: 1px solid #D9E2EC; border-radius: 8px; }}
QFrame#qcard {{ background: white; border: 1px solid #D9E2EC; border-radius: 8px; }}
QFrame#qcard[state="suggested"] {{ border: 1px solid #F2C94C; background: #FFFCF0; }}
QFrame#qcard[state="answered"] {{ border: 1px solid #9FD3B4; }}
QPushButton {{ background: white; border: 1px solid #BCCCDC; border-radius: 6px; padding: 6px 14px; }}
QPushButton:hover {{ background: {ACCENT_LIGHT}; }}
QPushButton:disabled {{ color: #9AA5B1; background: #F0F4F8; }}
QPushButton#primary {{ background: {ACCENT}; color: white; border: none; font-weight: 600; padding: 8px 18px; }}
QPushButton#primary:hover {{ background: #2A6299; }}
QPushButton#link {{ border: none; background: transparent; color: {ACCENT}; text-decoration: underline; padding: 2px; }}
QLineEdit, QPlainTextEdit, QComboBox, QSpinBox {{ background: white; border: 1px solid #BCCCDC; border-radius: 5px; padding: 5px; }}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus {{ border: 1px solid {ACCENT}; }}
QTableWidget {{ background: white; border: 1px solid #D9E2EC; gridline-color: #EEF2F6; selection-background-color: {ACCENT_LIGHT}; selection-color: #1F2933; }}
QHeaderView::section {{ background: #EEF2F6; border: none; border-bottom: 1px solid #D9E2EC; padding: 6px; font-weight: 600; }}
QProgressBar {{ border: 1px solid #BCCCDC; border-radius: 5px; text-align: center; background: white; height: 18px; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}
QListWidget#sections {{ background: white; border: 1px solid #D9E2EC; border-radius: 8px; }}
QListWidget#sections::item {{ padding: 9px 10px; }}
QListWidget#sections::item:selected {{ background: {ACCENT_LIGHT}; color: {ACCENT}; font-weight: 600; }}
QScrollArea {{ border: none; background: transparent; }}
QLabel#pill {{ border-radius: 9px; padding: 2px 9px; font-size: 8.5pt; font-weight: 600; }}
QStatusBar {{ background: white; border-top: 1px solid #D9E2EC; }}
QTabWidget::pane {{ border: 1px solid #D9E2EC; background: white; border-radius: 6px; }}
"""

PILL = {
    "Unanswered": ("#F0F4F8", "#486581"),
    "Suggested": ("#FFF3C4", "#8D6E00"),
    "Answered": ("#DEF7EC", "#046C4E"),
    "Gap": ("#FDE2E1", "#9B1C1C"),
    "To confirm": ("#FFF3C4", "#8D6E00"),
    "No gap": ("#DEF7EC", "#046C4E"),
    "Severe": ("#7F1D1D", "#FFFFFF"),
    "High": ("#BF4E14", "#FFFFFF"),
    "Medium": ("#F1A984", "#5C2A0E"),
    "Low": ("#FAE2D6", "#7A3B1C"),
    "Info": ("#FAE2D6", "#7A3B1C"),
    "No risk": ("#DEF7EC", "#046C4E"),
}


def pill_style(kind: str) -> str:
    bg, fg = PILL.get(kind, ("#F0F4F8", "#486581"))
    return f"background:{bg}; color:{fg}; border-radius:9px; padding:2px 9px; font-size:8.5pt; font-weight:600;"
