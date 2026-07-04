# ESP32 シリアルレス・デバッグガイド

USB シリアルを繋がずに ESP32（wifi-climate ファームウェア）を診断・復旧・更新する手順。

## 前提

- ファームウェア: `mcu-hal-sim-rs/firmware/original-esp32-wifi-climate`
  - 30秒ごとにセンサーデータを HTTP POST
  - バックグラウンドで OTA サーバー（ポート 8080）が常時稼働
- サーバー: Raspberry Pi (192.168.1.220) の FastAPI

## 1. ワンコマンド診断

Raspberry Pi 上で:

```bash
bash scripts/diagnose-device.sh work-room             # IP 自動検出
bash scripts/diagnose-device.sh work-room 192.168.1.208
```

チェック内容:

| # | チェック | NG のときの意味 |
|---|---------|----------------|
| 1 | IoT サーバー `/health` | サーバー停止（ESP32 は無関係） |
| 2 | `/api/sensors/latest` の受信経過時間 | 90秒超 = WARN（欠測の可能性）、600秒超 = NG（送信停止）|
| 3 | ESP32 への ping | WiFi 未接続・電源断・IP 変更 |
| 4 | OTA ポート 8080 | 閉じている = 旧ファームで起動している可能性 |
| 5 | サーバーログの POST 履歴 | 最後に届いた時刻の確認 |

## 2. 症状別の切り分けフロー

```
ダッシュボードに出ない
├─ サーバー /health が死んでいる → サーバー再起動（ESP32 は無実）
├─ ping 不達
│   ├─ 電源を確認（LED 点灯？ LCD に温度表示ある？）
│   │   ├─ LCD に温度が出ている → WiFi なし旧ファームが起動している
│   │   │   （OTA スロット問題。§4 参照 — シリアル接続が必要）
│   │   └─ 何も表示なし → 電源不良。USB 電源アダプタを交換
│   └─ ルーターの DHCP リース一覧で MAC 24:62:ab:f9:22:8c を探す
│       （IP が変わっただけなら ping 先を変えて再診断）
└─ ping 到達するが POST が来ない
    ├─ ポート 8080 が開いている → ファーム動作中。サーバー IP 変更が原因かも
    │   （ファームは RASPI_IP=192.168.1.220 を焼き込み。Pi の IP を固定すること）
    └─ ポート 8080 も閉じている → ファームがクラッシュループ。OTA で再書き込み（§3）
```

## 3. OTA ファームウェア更新（シリアル不要）

開発マシン（Mac）の `mcu-hal-sim-rs` リポジトリで:

```bash
source ~/export-esp.sh   # xtensa ツールチェーン

WIFI_SSID=TP_Link_Living WIFI_PSK=<psk> \
RASPI_IP=192.168.1.220 DEVICE_ID=work-room \
  ./scripts/flash-esp32.sh firmware/original-esp32-wifi-climate --ota <ESP32のIP>
```

スクリプトが失敗する場合の手動手順:

```bash
cd firmware/original-esp32-wifi-climate
WIFI_SSID=... WIFI_PSK=... RASPI_IP=192.168.1.220 DEVICE_ID=work-room \
  cargo build --release

espflash save-image --chip esp32 \
  target/xtensa-esp32-none-elf/release/original-esp32-wifi-climate /tmp/fw.bin

curl -X POST -H "Content-Type: application/octet-stream" \
  --data-binary @/tmp/fw.bin --max-time 120 http://<ESP32のIP>:8080/ota
# → "OTA OK" が返れば成功。ESP32 は自動再起動して新ファームで立ち上がる
```

更新後の確認（Pi 上で）:

```bash
bash scripts/diagnose-device.sh work-room   # 90秒以内に受信が再開すればOK
```

## 4. シリアルが必要になる唯一のケース

**OTA スロットが旧ファーム（WiFi なし）を指して起動した場合**はネットワークに現れないため、USB 接続が必要:

```bash
# Mac で。ポートを間違えないこと:
#   CP2102 (/dev/cu.usbserial-0001) = 対象 ESP32
#   CH340  (/dev/cu.usbserial-1130) = ESP32CAM（触らない）
espflash erase-region --port /dev/cu.usbserial-0001 0xe000 0x2000  # otadata 消去
espflash reset --port /dev/cu.usbserial-0001
```

> **実例（2026-07-04）**: 電源を切り替えた際、otadata が WiFi なしの旧スロットを
> 指したまま起動し、ネットワークから消えた。otadata 消去 → OTA receiver 起動 →
> wifi-climate を OTA 書き込みで復旧。**両スロットに WiFi + OTA 対応ファームを
> 入れておけば、以後このケースは発生しない**（現在はその状態）。

## 5. 監視の自動化（任意）

Pi の cron で 5 分ごとに死活監視:

```cron
*/5 * * * * bash /home/ubuntu/raspi-iot-server/scripts/diagnose-device.sh work-room | grep -q '\[NG\]' && echo "ESP32 down $(date)" >> /tmp/esp32-alerts.log
```
