APP_STYLE = """
* {
    font-size: 13px;
    color: #eef1f5;
}
QMainWindow, QWidget#appRoot { background: #0c0f14; }
QFrame#sidebar { background: #11151c; border-right: 1px solid #262d38; }
QFrame#navDivider { background: #2a313c; border: 0; }
QLabel#brand { font-size: 15px; font-weight: 600; }
QLabel#brandMark {
    background: #7c8cff; color: white; border-radius: 9px;
    font-size: 16px; font-weight: 700;
}
QLabel#navCaption, QLabel#eyebrow {
    color: #7f8a9a; font-size: 10px; font-weight: 600;
}
QPushButton#navButton {
    padding: 0; min-height: 40px; max-height: 40px;
    border: 0; border-radius: 10px; color: #aab3c0; background: transparent;
}
QPushButton#navButton:hover { background: #181e27; color: #f3f5f7; }
QPushButton#navButton:checked { background: #20263a; color: #dfe3ff; }
QLabel#navIcon { font-size: 21px; color: #eef1f5; background: transparent; }
QLabel#navText { font-size: 12px; color: #b9c2cf; background: transparent; }
QPushButton#navButton:checked QLabel { color: #eef1ff; }
QFrame#cloudStatus, QFrame#panel, QFrame#softPanel {
    background: #151a22; border: 1px solid #262d38; border-radius: 14px;
}
QFrame#softPanel { background: #1a202a; border-radius: 11px; }
QFrame#workingPathUsage {
    background: #141920; border: 1px solid #29313d; border-radius: 9px;
}
QLabel#cloudTitle { font-size: 11px; }
QLabel#muted, QLabel#cardMeta, QLabel#detailMeta { color: #8e99a8; }
QLabel#pageTitle { font-size: 20px; font-weight: 600; }
QLabel#sectionTitle { font-size: 13px; font-weight: 600; }
QLabel#detailTitle { font-size: 20px; font-weight: 600; }
QLabel#statusChip {
    background: #292a25; color: #e1b967; border-radius: 8px;
    padding: 6px 10px; font-size: 11px;
}
QLabel#warningChip {
    background: #352b1e; color: #e7bd6d; border-radius: 7px;
    padding: 4px 7px; font-size: 10px;
}
QLabel#connectedChip {
    background: #17281f; color: #69d29a; border-radius: 8px;
    padding: 0 10px; font-size: 11px;
}
QLabel#detailValue { font-size: 14px; color: #eef1f5; }
QLabel#tag {
    background: #242b36; color: #cbd1da; border-radius: 7px;
    padding: 4px 7px; font-size: 11px;
}
QPushButton#primaryButton {
    background: #7c8cff; color: white; border: 0; border-radius: 10px;
    min-height: 40px; padding: 0 16px; font-weight: 600;
}
QPushButton#primaryButton:hover { background: #8b99ff; }
QPushButton#primaryButton:disabled { background: #252b36; color: #667181; }
QPushButton#secondaryButton {
    background: #242b36; color: #eef1f5; border: 1px solid #394252;
    border-radius: 9px; min-height: 36px; padding: 0 13px;
}
QPushButton#secondaryButton:hover { background: #2b3441; }
QPushButton#primaryButton[resizerAction="true"],
QPushButton#secondaryButton[resizerAction="true"] {
    border-radius: 9px; min-height: 38px; max-height: 38px;
    padding: 0; font-weight: 600;
}
QPushButton#primaryButton[resizerAction="true"] { border: 1px solid #7c8cff; }
QPushButton#secondaryButton[resizerAction="true"] { border: 1px solid #394252; }
QPushButton#primaryButton[resizerAction="true"]:disabled { border-color: #252b36; }
QPushButton#ghostButton {
    background: transparent; color: #aeb8c7; border: 0;
    border-radius: 8px; min-height: 34px; padding: 0 9px;
}
QPushButton#ghostButton:hover { background: #202630; color: white; }
QPushButton#nodePaletteButton {
    background: #1a2029; color: #c8d0db; border: 1px solid #2c3542;
    border-radius: 8px; min-height: 38px; padding: 0 10px; text-align: left;
}
QPushButton#nodePaletteButton:hover { background: #222a35; border-color: #58657a; }
QFrame#articlesToolbar {
    background: #151a22; border: 1px solid #262d38; border-radius: 10px;
}
QPushButton#articlesToolButton {
    background: transparent; color: #d3d9e2; border: 1px solid #343e4c;
    border-radius: 7px; min-height: 34px; padding: 0 12px;
}
QPushButton#articlesToolButton:hover { background: #222a35; color: white; }
QPushButton#pathButton {
    background: #11161d; color: #c6ced9; border: 1px solid #303846;
    border-radius: 7px; min-height: 34px; padding: 0 12px; text-align: left;
}
QPushButton#articlesInlineButton {
    background: transparent; color: #9eabff; border: 0; padding: 2px 8px;
}
QPushButton#articlesInlineButton:hover { color: white; background: #20263a; }
QPushButton#dangerButton {
    background: #281b1d; color: #e58a91; border: 1px solid #543036;
    border-radius: 8px; min-height: 34px; padding: 0 12px;
}
QPushButton#dangerCompactButton {
    background: #543036; color: white; border: 0; border-radius: 6px;
    min-width: 28px; max-width: 28px; min-height: 26px; max-height: 26px;
}
QPushButton#compactButton {
    background: #242b36; color: white; border: 1px solid #394252;
    border-radius: 6px; min-width: 34px; max-width: 34px; min-height: 30px;
}
QPushButton#compactButton:checked { background: #4452a8; border-color: #7887ff; }
QGroupBox#settingsCard {
    background: #171d26; border: 1px solid #2b3441; border-radius: 10px;
    margin-top: 13px; padding: 14px 12px 10px 12px; font-weight: 600;
}
QGroupBox#settingsCard::title {
    subcontrol-origin: margin; left: 12px; padding: 0 5px; color: #cdd4de;
}
QGraphicsView#pipelineCanvas {
    background: #10151c; border: 1px solid #262d38; border-radius: 12px;
}
QListWidget#pipelineProfileList, QListWidget#pipelineAssignmentList {
    background: #11161d; border: 1px solid #29313d; border-radius: 9px;
    padding: 4px; outline: 0;
}
QScrollArea#routeDestinationBlocks {
    background: #11161d; border: 1px solid #29313d; border-radius: 9px;
    outline: 0;
}
QScrollArea#routeDestinationBlocks > QWidget > QWidget { background: #11161d; }
QFrame#routeFolderBlock {
    background: #171d26; border: 1px solid #29323f; border-radius: 8px;
}
QFrame#routeStageBlock {
    background: #20263a; border: 1px solid #3b4660; border-radius: 8px;
}
QLabel#routePathLabel { color: #d6dce5; background: transparent; }
QListWidget#pipelineProfileList::item, QListWidget#pipelineAssignmentList::item {
    border-radius: 7px; padding: 9px 8px; margin: 2px 0;
}
QListWidget#pipelineProfileList::item:selected {
    background: #252e49; color: #f2f4f8;
}
QListWidget#pipelineAssignmentList::item:selected {
    background: #202838; color: #eef1f5;
}
QWidget#pipelineProperties { background: transparent; }
QListWidget#pipelineNodePalette {
    background: transparent; border: 0; padding: 0; outline: 0;
}
QListWidget#pipelineNodePalette::item {
    background: #202733; color: #dce2eb; border: 1px solid #354050;
    border-radius: 7px; padding: 3px 7px; margin: 1px 3px;
}
QListWidget#pipelineNodePalette::item:hover,
QListWidget#pipelineNodePalette::item:selected {
    background: #293450; color: white; border-color: #6f7ee8;
}
QLabel#testChip {
    background: #2a2418; color: #efb95d; border: 1px solid #554524;
    border-radius: 8px; padding: 7px 10px;
}
QFrame#pipelineTestDrop {
    background: #171d26; border: 1px dashed #6f7ee8; border-radius: 12px;
}
QFrame#pipelineRuleCard {
    background: #141a22; border: 1px solid #2b3441; border-radius: 8px;
}
QFrame#pipelineTemplateEditor {
    background: #11161d; border: 1px solid #2b3441; border-radius: 9px;
}
QListWidget#pipelineTemplateTokens {
    background: transparent; border: 0; outline: 0; padding: 2px;
}
QListWidget#pipelineTemplateTokens::item {
    background: #1b222d; color: #dce2eb; border: 1px solid #303a48;
    border-radius: 7px; padding: 4px 8px; margin-right: 4px;
}
QListWidget#pipelineTemplateTokens::item:selected {
    background: #34416b; color: white; border-color: #7c8cff;
}
QLabel#pipelineTemplatePreview {
    background: #141a22; color: #b9c3d2; border: 1px solid #29323f;
    border-radius: 7px; padding: 7px 9px;
}
QLabel#warningText {
    background: #2a2118; color: #e5b667; border: 1px solid #544024;
    border-radius: 8px; padding: 8px;
}
QPushButton#marketplaceTab {
    background: #11161d; color: #8e99a8; border: 1px solid #29313d;
    border-radius: 9px; min-height: 38px; padding: 0 18px; font-weight: 600;
}
QPushButton#marketplaceTab:hover { background: #1a202a; color: #eef1f5; }
QPushButton#marketplaceTab:checked { background: #7c8cff; color: white; border-color: #7c8cff; }
QPushButton#subtypeHeader {
    background: #1a202a; color: #eef1f5; border: 1px solid #29313d;
    border-radius: 10px; min-height: 42px; padding: 0 11px;
    text-align: left; font-weight: 600;
}
QPushButton#subtypeHeader:hover { background: #1e2530; border-color: #354050; }
QPushButton#storeHeader {
    background: transparent; color: #8e99a8; border: 0;
    min-height: 30px; padding: 0 10px; text-align: left; font-size: 11px;
}
QPushButton#storeHeader:hover { color: #cdd4de; }
QPushButton#supplyCard {
    background: #141a22; color: #eef1f5; border: 1px solid #252d38;
    border-radius: 10px; text-align: left;
}
QPushButton#supplyCard:hover { background: #19202a; border-color: #354050; }
QPushButton#supplyCard:checked { background: #20263a; border: 1px solid #6877dc; }
QPushButton#deliveryQueueRow {
    background: #141a22; color: #eef1f5; border: 1px solid #252d38;
    border-radius: 10px; text-align: left;
}
QPushButton#deliveryQueueRow:hover { background: #19202a; border-color: #354050; }
QPushButton#deliveryQueueRow:checked { background: #20263a; border: 1px solid #6877dc; }
QWidget#supplyContainer { background: transparent; }
QScrollArea#supplyScroll { background: transparent; border: 0; }
QListWidget#supplyList {
    background: transparent; border: 0; outline: 0; padding: 0;
}
QListWidget#supplyList::item {
    border-bottom: 1px solid #262d38; padding: 0; margin: 0;
}
QListWidget#supplyList::item:selected { background: #20263a; border-left: 3px solid #7c8cff; }
QTreeWidget#supplyTree {
    background: transparent; border: 0; outline: 0; padding: 5px;
}
QTreeWidget#supplyTree::item {
    min-height: 36px; padding: 3px 7px; border-radius: 7px; color: #b9c1cc;
}
QTreeWidget#supplyTree::item:hover { background: #1a202a; color: #f3f5f7; }
QTreeWidget#supplyTree::item:selected { background: #20263a; color: #eef1ff; }
QTreeWidget#supplyTree::branch { background: transparent; }
QTreeWidget#supplyTree::branch:selected { background: #20263a; }
QProgressBar {
    background: #252c36; border: 0; border-radius: 2px; min-height: 4px; max-height: 4px;
}
QProgressBar::chunk { background: #7c8cff; border-radius: 2px; }
QScrollArea { border: 0; background: transparent; }
QScrollArea > QWidget > QWidget { background: transparent; }
QLineEdit, QComboBox, QDoubleSpinBox {
    background: #11161d; border: 1px solid #303846; border-radius: 9px;
    min-height: 38px; padding: 0 10px; selection-background-color: #7c8cff;
}
QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus { border: 1px solid #7c8cff; }
QComboBox::drop-down { border: 0; width: 25px; }
QComboBox QAbstractItemView {
    background: #171c24; color: #eef1f5; border: 1px solid #303846;
    selection-background-color: #20263a;
}
QListWidget {
    background: #11161d; color: #c4ccd7; border: 1px solid #262d38;
    border-radius: 9px; outline: 0; padding: 4px;
}
QListWidget::item { min-height: 34px; padding: 3px 7px; border-radius: 6px; }
QListWidget::item:hover { background: #1a202a; }
QListWidget::item:selected { background: #20263a; color: #eef1ff; }
QTabWidget::pane {
    background: #151a22; border: 1px solid #262d38; border-radius: 12px;
    top: 7px;
}
QTabBar::tab {
    background: #11161d; color: #8e99a8; border: 1px solid #262d38;
    padding: 9px 16px; min-width: 150px; margin-right: 8px;
    border-radius: 8px;
}
QTabBar::tab:selected { background: #20263a; color: #eef1ff; }
QTabBar::tab:hover { color: #eef1f5; }
QTableWidget {
    background: transparent; alternate-background-color: #171c24;
    border: 0; gridline-color: #262d38; outline: 0;
}
QTreeWidget {
    background: #11161d; alternate-background-color: #171c24;
    border: 0; outline: 0;
}
QTreeWidget#yandexFolderTree { show-decoration-selected: 1; }
QTreeWidget#yandexFolderTree::item { min-height: 29px; padding: 1px 6px; border-radius: 0; }
QTreeWidget#yandexFolderTree::item:hover { background: #19202a; }
QTreeWidget#yandexFolderTree::item:selected { background: #27304a; color: #eef1ff; }
QTreeWidget#yandexFolderTree::branch:has-siblings:!adjoins-item { border-image: url(rex_workspace/assets/tree-line.svg) 0; }
QTreeWidget#yandexFolderTree::branch:has-siblings:adjoins-item { border-image: url(rex_workspace/assets/tree-tee.svg) 0; }
QTreeWidget#yandexFolderTree::branch:!has-siblings:adjoins-item { border-image: url(rex_workspace/assets/tree-end.svg) 0; }
QTreeWidget#yandexFolderTree::branch:closed:has-children { image: url(rex_workspace/assets/tree-chevron-right.svg); }
QTreeWidget#yandexFolderTree::branch:open:has-children { image: url(rex_workspace/assets/tree-chevron-down.svg); }
QTreeWidget#yandexFolderTree::branch:selected { background: #27304a; }
QTreeWidget#rexArticlesTree {
    background: #11161d; border: 1px solid #262d38; border-radius: 9px;
}
QTreeWidget#rexArticlesTree::item { min-height: 30px; padding: 2px 6px; border-bottom: 1px solid #1f2630; }
QTreeWidget#rexArticlesTree::item:hover { background: #19202a; }
QTableWidget#resizerTable, QTableWidget#printSizesTable {
    background: #141a22; alternate-background-color: #19202a;
    border: 1px solid #262d38; border-radius: 10px;
    padding: 4px; gridline-color: transparent; selection-background-color: #27304a;
}
QTableWidget#resizerTable::item, QTableWidget#printSizesTable::item {
    background: transparent; border: 0; border-bottom: 1px solid #222936;
    padding: 4px 6px; color: #d7dde6;
}
QTableWidget#resizerTable::item { padding-left: 0; padding-right: 0; }
QTableWidget#resizerTable::item:selected, QTableWidget#printSizesTable::item:selected {
    background: #27304a; color: white;
}
QSplitter#resizerBodySplitter::handle {
    background: transparent; width: 14px;
}
QSplitter#resizerBodySplitter::handle:hover { background: #262d38; border-radius: 3px; }
QComboBox#resizerCellCombo, QComboBox#resizerPresetTarget {
    background: #202833; border: 1px solid #2b3543; border-radius: 6px;
    min-height: 28px; max-height: 28px; padding: 0 22px 0 8px;
}
QComboBox#resizerCellCombo:hover, QComboBox#resizerPresetTarget:hover { background: #27313e; border-color: #46536a; }
QComboBox#resizerCellCombo:focus, QComboBox#resizerPresetTarget:focus { background: #27313e; border-color: #6877dc; }
QComboBox#resizerCellCombo[resizerMainCell="true"] { margin: 0 3px; }
QComboBox#resizerCellCombo::drop-down, QComboBox#resizerPresetTarget::drop-down {
    subcontrol-origin: padding; subcontrol-position: center right;
    width: 20px; border: 0;
}
QComboBox#resizerCellCombo::down-arrow, QComboBox#resizerPresetTarget::down-arrow {
    image: url(rex_workspace/assets/tree-chevron-down.svg); width: 10px; height: 10px;
}
QComboBox#resizerCellCombo QAbstractItemView, QComboBox#resizerPresetTarget QAbstractItemView {
    background: #171d26; color: #e6eaf0; border: 1px solid #354050;
    border-radius: 8px; outline: 0; padding: 4px;
    selection-background-color: #27304a; selection-color: white;
}
QComboBox#resizerCellCombo QAbstractItemView::item, QComboBox#resizerPresetTarget QAbstractItemView::item { min-height: 30px; padding: 3px 8px; }
QLineEdit#resizerCellInput {
    background: #202833; color: #eef1f5; border: 1px solid #2b3543;
    border-radius: 6px; min-height: 28px; max-height: 28px; padding: 0 6px;
}
QLineEdit#resizerCellInput[resizerMainCell="true"] {
    margin-left: 3px; margin-right: 3px; padding-left: 0px; padding-right: 0px;
}
QLineEdit#resizerCellInput:hover { background: #27313e; border-color: #46536a; }
QLineEdit#resizerCellInput:focus { background: #27313e; border-color: #7c8cff; }
QPushButton#thumbnailButton {
    background: transparent; color: #aeb9ff; border: 0;
    border-radius: 6px; min-width: 26px; max-width: 26px;
    min-height: 26px; max-height: 26px; font-size: 14px;
}
QPushButton#thumbnailButton:hover { background: #2a3341; color: white; }
QLabel#imagePreview { background: #0c1016; border: 1px solid #262d38; border-radius: 12px; }
QLabel#mugLayoutPreview {
    background: #0c1016; color: #778291; border: 1px solid #262d38;
    border-radius: 12px;
}
QWidget#mugLayoutTiles { background: #0c1016; border: 1px solid #262d38; border-radius: 12px; }
QLabel#mugLayoutTile {
    background: #121821; color: #778291; border: 1px solid #303a49;
    border-radius: 8px;
}
QLabel#mugLayoutTile:hover { border-color: #7785c9; }
QLabel#mugLayoutTile[active="true"] { border: 2px solid #7c8cff; }
QLabel#mugLayoutHoverPreview {
    background: #111720; border: 2px solid #7c8cff; border-radius: 10px;
    padding: 8px;
}
QListWidget#mugPrintList::item { min-height: 38px; }
QListWidget#mugGroupList::item { min-height: 36px; }
QFrame#databasePreviewPanel {
    background: #11161d; border: 1px solid #29313d; border-radius: 10px;
}
QLabel#printDatabasePreview {
    background: #0c1016; color: #778291; border: 0; border-radius: 8px;
}
QTableWidget#previewDatabaseTable {
    background: #151a22; alternate-background-color: #1a202a;
    border: 1px solid #2b3441; border-radius: 8px;
}
QTableWidget#printSizesTable::item { padding: 0; }
QTableWidget#resizerPresetTable::item { padding: 0; }
QTableWidget#resizerPresetTable QComboBox#resizerPresetTarget { margin: 4px; }
QHeaderView::section {
    background: #11161d; color: #8e99a8; border: 0;
    border-bottom: 1px solid #262d38; padding: 9px; font-weight: 600;
}
QTableWidget::item { padding: 8px; border-bottom: 1px solid #222936; }
QTableWidget::item:selected { background: #20263a; }
QDialog { background: #11151c; }
QDialog QLabel#dialogTitle { font-size: 20px; font-weight: 600; }
QToolTip { background: #252c37; color: white; border: 1px solid #3a4351; padding: 6px; }
"""
