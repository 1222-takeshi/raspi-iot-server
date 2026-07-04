#!/usr/bin/env bash
# scripts/diagnose-device.sh — ESP32 デバイスをシリアル接続なしで診断する
#
# Raspberry Pi 上で実行:
#   bash scripts/diagnose-device.sh [device_id] [esp32_ip]
#
# 例:
#   bash scripts/diagnose-device.sh work-room 192.168.1.208
#   bash scripts/diagnose-device.sh              # デフォルト: work-room, IP自動検出
set -uo pipefail

DEVICE_ID="${1:-work-room}"
ESP32_IP="${2:-}"
SERVER="http://localhost:8000"

GREEN='\033[0;32m'; RED='\033[0;31m'; YELLOW='\033[1;33m'; NC='\033[0m'
ok()   { echo -e "${GREEN}[OK]${NC}   $*"; }
ng()   { echo -e "${RED}[NG]${NC}   $*"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $*"; }

echo "=== ESP32 診断: device_id=${DEVICE_ID} ==="
echo

# ── 1. サーバー生存確認 ──────────────────────────────────────────────────────
if curl -sf --max-time 3 "${SERVER}/health" > /dev/null; then
  ok "IoTサーバー稼働中 (${SERVER})"
else
  ng "IoTサーバーが応答しません。まずサーバーを起動してください:"
  echo "     sudo systemctl start raspi-iot-server  (または bash /tmp/start-iot.sh)"
  exit 1
fi

# ── 2. 最終受信時刻の確認 ────────────────────────────────────────────────────
LATEST=$(curl -sf --max-time 3 "${SERVER}/api/sensors/latest?device_id=${DEVICE_ID}")
if [ -z "$LATEST" ] || [ "$LATEST" = "null" ]; then
  ng "device_id=${DEVICE_ID} のデータがサーバーに存在しません"
else
  AGE=$(echo "$LATEST" | python3 -c "
import sys, json
from datetime import datetime, timezone
try:
    ts_str = json.load(sys.stdin)['timestamp']
    ts = datetime.fromisoformat(ts_str.replace('Z', '+00:00'))
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    print(int((datetime.now(timezone.utc) - ts).total_seconds()))
except Exception:
    sys.exit(1)
") || AGE=""
  if [ -z "$AGE" ]; then
    ng "timestamp の解析に失敗しました（レスポンス: $LATEST）"
  elif [ "$AGE" -lt 90 ]; then
    ok "最終受信: ${AGE}秒前 — デバイスは正常に送信中"
  elif [ "$AGE" -lt 600 ]; then
    warn "最終受信: ${AGE}秒前 — 停止した可能性 (通常30秒間隔)"
  else
    ng "最終受信: ${AGE}秒前 ($(($AGE / 60))分前) — デバイスが停止しています"
  fi
  echo "     $LATEST"
fi
echo

# ── 3. ESP32 のネットワーク到達性 ────────────────────────────────────────────
if [ -z "$ESP32_IP" ]; then
  # Espressif OUI (24:62:ab 等) を ARP テーブルから探す
  ESP32_IP=$(ip neigh show | grep -iE '24:62:ab|24:0a:c4|30:ae:a4|a4:cf:12|8c:aa:b5' | awk '{print $1}' | head -1)
  if [ -z "$ESP32_IP" ]; then
    warn "ESP32 の IP を自動検出できませんでした。IP を引数で指定してください。"
    echo "     使い方: bash scripts/diagnose-device.sh ${DEVICE_ID} <ESP32_IP>"
    exit 0
  fi
  echo "   (ARP から ESP32 を検出: ${ESP32_IP})"
fi

if ping -c 2 -W 2 "$ESP32_IP" > /dev/null 2>&1; then
  ok "ESP32 (${ESP32_IP}) に ping 到達"
else
  ng "ESP32 (${ESP32_IP}) に ping 不達 — WiFi 未接続・電源断・IP変更の可能性"
  echo "     対処: 1) 電源を確認  2) ルーターのDHCPリース一覧を確認"
  echo "           3) USBを繋いでシリアルログ確認（最終手段）"
  exit 1
fi

# ── 4. OTA ポートの確認（= ファームウェアが正常動作しているか）──────────────
if curl -sf --max-time 3 -o /dev/null "http://${ESP32_IP}:8080/" 2>/dev/null; then
  ok "OTA ポート (8080) 応答あり — ファームウェア正常動作中"
else
  # 接続拒否とタイムアウトを区別
  if nc -z -w 2 "$ESP32_IP" 8080 2>/dev/null; then
    ok "OTA ポート (8080) オープン — ファームウェア正常動作中"
  else
    warn "OTA ポート (8080) 閉鎖 — 旧ファーム(WiFiなし)か OTA なしファームの可能性"
  fi
fi
echo

# ── 5. 直近の POST 履歴 ──────────────────────────────────────────────────────
echo "── 直近の受信履歴 (サーバーログ) ──"
grep "POST /api/sensors/reading" /tmp/iot-server.log 2>/dev/null | tail -3 || \
  journalctl -u raspi-iot-server --no-pager -n 100 2>/dev/null | grep "POST /api/sensors/reading" | tail -3 || \
  echo "   (ログが見つかりません)"
echo
echo "=== 診断完了 ==="
