"""Shared colors and widget styling for the instrument and its dialogs."""

PANEL = "#111d22"
EDITOR = "#152329"
EDGE = "#344c55"
INK = "#e7f1ed"
SECONDARY = "#a9c0c2"
MINT = "#9dd9ce"
AMBER = "#f2bb79"

INSTRUMENT_STYLE = f"""
    QWidget {{ color: {INK}; }}
    QWidget#instrument, QDialog {{ background: #1b2a30; }}
    QLabel {{ background: transparent; }}
    QLabel[quiet="true"] {{ color: {SECONDARY}; }}
    QLabel#wordmark {{ color: {INK}; font-weight: 700; font-size: 11pt; }}
    QPushButton, QComboBox, QSpinBox, QDoubleSpinBox {{
        background: #263940;
        border: 1px solid #49636c;
        border-radius: 4px;
        padding: 3px 7px;
    }}
    QPushButton:hover, QComboBox:hover {{ border-color: {MINT}; }}
    QPushButton:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
        border-color: {AMBER};
    }}
    QPushButton:checked {{ background: {MINT}; color: {PANEL}; border-color: {MINT}; }}
    QPushButton#mute:checked, QPushButton#record:checked {{
        background: #a33147; color: white; border-color: #e98e9b;
    }}
    QPushButton:disabled {{ color: #9aabad; background: #253137; border-color: {EDGE}; }}
    QComboBox {{ padding-right: 18px; }}
    QPushButton[fileAction="true"] {{ padding-left: 5px; padding-right: 5px; }}
    QComboBox QAbstractItemView {{
        background: #263940; border: 1px solid #49636c;
        selection-background-color: #43686d; selection-color: white;
    }}
    QCheckBox {{ spacing: 4px; }}
    QCheckBox::indicator {{
        width: 11px; height: 11px; border: 1px solid #829aa0;
        border-radius: 3px; background: {PANEL};
    }}
    QCheckBox::indicator:checked {{ background: {MINT}; border-color: {MINT}; }}
    QCheckBox::indicator:focus {{ border-color: {AMBER}; }}
    QSlider::groove:horizontal {{ height: 4px; background: #435d65; border-radius: 2px; }}
    QSlider::handle:horizontal {{
        width: 9px; margin: -5px 0; background: {MINT}; border-radius: 3px;
    }}
    QSlider::handle:horizontal:focus {{ background: {AMBER}; }}
    QToolTip {{ color: {INK}; background: #24343b; border: 1px solid #6d838b; }}
    QTabWidget::pane {{ background: {EDITOR}; border: 1px solid {EDGE}; }}
    QTabWidget > QWidget {{ background: {EDITOR}; }}
    QTabBar::tab {{
        background: #263940; color: {SECONDARY}; border-bottom: 2px solid {EDGE};
        padding: 6px 12px;
    }}
    QTabBar::tab:selected {{ color: {INK}; border-bottom-color: {MINT}; }}
    QScrollArea {{ background: {EDITOR}; border: 1px solid {EDGE}; }}
    QScrollArea > QWidget > QWidget {{ background: {EDITOR}; }}
"""
