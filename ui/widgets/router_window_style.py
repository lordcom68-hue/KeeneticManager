"""Router workspace styles composed with the application stylesheet."""

ROUTER_WINDOW_STYLE = """
QMainWindow#routerWorkspaceWindow QToolButton#routerHeaderAction {
    color: #cbd5e1;
    background: transparent;
    border: 1px solid palette(mid);
    border-radius: 8px;
    font-size: 19px;
    font-weight: 600;
}

QMainWindow#routerWorkspaceWindow QToolButton#routerHeaderAction:hover:enabled {
    color: #f8fafc;
    background: rgba(96, 165, 250, 31);
    border-color: #60a5fa;
}

QMainWindow#routerWorkspaceWindow QToolButton#routerHeaderAction:disabled {
    color: #64748b;
    background: transparent;
    border-color: rgba(100, 116, 139, 89);
}

QMainWindow#routerWorkspaceWindow QPushButton#routerEditButton,
QMainWindow#routerWorkspaceWindow QPushButton#routerDeleteButton {
    background: transparent;
    border: 1px solid palette(mid);
    border-radius: 8px;
    font-weight: 600;
}

QMainWindow#routerWorkspaceWindow QPushButton#routerEditButton:hover:enabled {
    background: rgba(96, 165, 250, 26);
    border-color: #60a5fa;
}

QMainWindow#routerWorkspaceWindow QPushButton#routerDeleteButton:hover:enabled {
    color: #fecdd3;
    background: rgba(251, 113, 133, 26);
    border-color: #fb7185;
}

QMainWindow#routerWorkspaceWindow QLabel#routerTitle {
    font-size: 26px;
    font-weight: 700;
}

QMainWindow#routerWorkspaceWindow QLabel#statusLabel {
    font-size: 16px;
    font-weight: 600;
}

QMainWindow#routerWorkspaceWindow QLabel#cardTitle {
    font-size: 13px;
    font-weight: 600;
}

QMainWindow#routerWorkspaceWindow QLabel#metricValue {
    font-size: 20px;
    font-weight: 700;
}

QMainWindow#routerWorkspaceWindow QFrame#systemMetricChip {
    background: rgba(30, 41, 59, 66);
    border: 1px solid rgba(100, 116, 139, 89);
    border-radius: 10px;
}

QMainWindow#routerWorkspaceWindow QLabel#systemMetricTitle {
    color: #94a3b8;
    font-size: 12px;
    font-weight: 600;
    border: none;
    background: transparent;
}

QMainWindow#routerWorkspaceWindow QLabel#systemMetricValue {
    color: palette(text);
    font-size: 19px;
    font-weight: 700;
    border: none;
    background: transparent;
}

QMainWindow#routerWorkspaceWindow QProgressBar#cpuMetricProgress,
QMainWindow#routerWorkspaceWindow QProgressBar#memoryMetricProgress {
    min-height: 5px;
    max-height: 5px;
    border: none;
    border-radius: 2px;
    background: rgba(100, 116, 139, 64);
}

QMainWindow#routerWorkspaceWindow QProgressBar {
    min-height: 18px;
    text-align: center;
}

QMainWindow#routerWorkspaceWindow QPushButton {
    min-height: 30px;
}

QMainWindow#routerWorkspaceWindow QLineEdit,
QMainWindow#routerWorkspaceWindow QComboBox {
    min-height: 28px;
}

QMainWindow#routerWorkspaceWindow QFrame#internetConnectionCard {
    border: 1px solid palette(mid);
    border-radius: 10px;
}

QMainWindow#routerWorkspaceWindow QLabel#internetCardTitle {
    font-size: 17px;
    font-weight: 700;
}

QMainWindow#routerWorkspaceWindow QLabel#internetStatusOnline {
    font-size: 14px;
    font-weight: 600;
}

QMainWindow#routerWorkspaceWindow QLabel#emptyInternetState {
    font-size: 16px;
    font-weight: 600;
    min-height: 52px;
}

QMainWindow#routerWorkspaceWindow QFrame#detailedConnectionCard {
    border: 1px solid palette(mid);
    border-radius: 12px;
}

QMainWindow#routerWorkspaceWindow QLabel#connectionRoleTitle {
    font-size: 19px;
    font-weight: 700;
}

QMainWindow#routerWorkspaceWindow QLabel#connectionInterfaceTitle {
    font-size: 14px;
}

QMainWindow#routerWorkspaceWindow QLabel#connectionStatusOnline {
    font-weight: 700;
}

QMainWindow#routerWorkspaceWindow QLabel#connectionStatusOffline {
    font-weight: 700;
}

QMainWindow#routerWorkspaceWindow QLabel#connectionFieldName {
    font-weight: 600;
}

QMainWindow#routerWorkspaceWindow QFrame#wifiNetworkCard,
QMainWindow#routerWorkspaceWindow QFrame#wifiSettingsNetworkCard {
    border: 1px solid palette(mid);
    border-radius: 10px;
}

QMainWindow#routerWorkspaceWindow QFrame#wifiClientCard {
    border: 1px solid palette(mid);
    border-radius: 8px;
}

QMainWindow#routerWorkspaceWindow QLabel#wifiGroupTitle {
    font-size: 17px;
    font-weight: 700;
}

QMainWindow#routerWorkspaceWindow QLabel#wifiSsidTitle {
    font-size: 15px;
}

QMainWindow#routerWorkspaceWindow QLabel#wifiClientsTitle,
QMainWindow#routerWorkspaceWindow QLabel#wifiClientName {
    font-size: 14px;
    font-weight: 700;
}

QMainWindow#routerWorkspaceWindow QLabel#wifiFieldName {
    font-weight: 600;
}

QMainWindow#routerWorkspaceWindow QLabel#settingsDisconnectedLabel,
QMainWindow#routerWorkspaceWindow QLabel#routerDisconnectedLabel {
    font-size: 14px;
    font-weight: 400;
}
"""
