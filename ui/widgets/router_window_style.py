"""Window-local styles layered on top of the shared application theme."""

ROUTER_WINDOW_STYLE = """
QToolButton#routerHeaderAction {
    color: #cbd5e1;
    background: transparent;
    border: 1px solid palette(mid);
    border-radius: 8px;
    font-size: 19px;
    font-weight: 600;
}

QToolButton#routerHeaderAction:hover:enabled {
    color: #ffffff;
    background: rgba(96, 165, 250, 31);
    border-color: #60a5fa;
}

QToolButton#routerHeaderAction:disabled {
    color: #64748b;
    background: transparent;
    border-color: rgba(100, 116, 139, 89);
}

QPushButton#routerEditButton,
QPushButton#routerDeleteButton {
    background: transparent;
    border: 1px solid palette(mid);
    border-radius: 8px;
    font-weight: 600;
}

QPushButton#routerEditButton:hover:enabled {
    background: rgba(96, 165, 250, 26);
    border-color: #60a5fa;
}

QPushButton#routerDeleteButton:hover:enabled {
    color: #fecdd3;
    background: rgba(251, 113, 133, 26);
    border-color: #fb7185;
}

QLabel#routerTitle {
    font-size: 26px;
    font-weight: 700;
}

QLabel#statusLabel {
    font-size: 16px;
    font-weight: 600;
}

QLabel#cardTitle {
    font-size: 13px;
    font-weight: 600;
}

QLabel#metricValue {
    font-size: 20px;
    font-weight: 700;
}

QFrame#systemMetricChip {
    background: rgba(30, 41, 59, 66);
    border: 1px solid rgba(100, 116, 139, 89);
    border-radius: 10px;
}

QLabel#systemMetricTitle {
    color: #94a3b8;
    font-size: 12px;
    font-weight: 600;
    border: none;
    background: transparent;
}

QLabel#systemMetricValue {
    color: palette(text);
    font-size: 19px;
    font-weight: 700;
    border: none;
    background: transparent;
}

QProgressBar#cpuMetricProgress,
QProgressBar#memoryMetricProgress {
    min-height: 5px;
    max-height: 5px;
    border: none;
    border-radius: 2px;
    background: rgba(100, 116, 139, 64);
}

QProgressBar {
    min-height: 18px;
    text-align: center;
}

QPushButton {
    min-height: 30px;
}

QLineEdit,
QComboBox {
    min-height: 28px;
}

QFrame#internetConnectionCard {
    border: 1px solid palette(mid);
    border-radius: 10px;
}

QLabel#internetCardTitle {
    font-size: 17px;
    font-weight: 700;
}

QLabel#internetStatusOnline {
    font-size: 14px;
    font-weight: 600;
}

QLabel#emptyInternetState {
    font-size: 16px;
    font-weight: 600;
    min-height: 52px;
}

QFrame#detailedConnectionCard {
    border: 1px solid palette(mid);
    border-radius: 12px;
}

QLabel#connectionRoleTitle {
    font-size: 19px;
    font-weight: 700;
}

QLabel#connectionInterfaceTitle {
    font-size: 14px;
}

QLabel#connectionStatusOnline {
    font-weight: 700;
}

QLabel#connectionStatusOffline {
    font-weight: 700;
}

QLabel#connectionFieldName {
    font-weight: 600;
}

QFrame#wifiNetworkCard,
QFrame#wifiSettingsNetworkCard {
    border: 1px solid palette(mid);
    border-radius: 10px;
}

QFrame#wifiClientCard {
    border: 1px solid palette(mid);
    border-radius: 8px;
}

QLabel#wifiGroupTitle {
    font-size: 17px;
    font-weight: 700;
}

QLabel#wifiSsidTitle {
    font-size: 15px;
}

QLabel#wifiClientsTitle,
QLabel#wifiClientName {
    font-size: 14px;
    font-weight: 700;
}

QLabel#wifiFieldName {
    font-weight: 600;
}

QLabel#settingsDisconnectedLabel,
QLabel#routerDisconnectedLabel {
    font-size: 14px;
    font-weight: 400;
}
"""
