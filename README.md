# raspi-iot-server

Raspberry Pi を IoT サーバーとして運用するためのモノレポ。  
WiFi に接続した ESP32 がデータを HTTP POST し、Raspi が収集・保存。Web ダッシュボードでリアルタイムモニタリングする。

## アーキテクチャ

```
ESP32 (room-a) ──┐
ESP32 (room-b) ──┼── WiFi → POST /api/sensors/reading → Raspi FastAPI + SQLite
ESP32 (room-c) ──┘                                              │
                                                     Browser ← WebSocket push
```

## 構成

```
raspi-iot-server/
├── server/          # FastAPI + SQLite バックエンド
│   ├── main.py
│   ├── database.py
│   ├── schemas.py
│   ├── routes/sensors.py      # REST API + POST ingest
│   └── static/                # Web ダッシュボード
├── esp32/
│   └── dht-wifi-poster/       # Arduino サンプルスケッチ (DHT22)
├── deploy/          # systemd サービス、セットアップスクリプト
└── .github/         # Issue / PR テンプレート
```

## 開発ルール

詳細は [CONTRIBUTING.md](./CONTRIBUTING.md) を参照。

## API

| Method | Path | 説明 |
|--------|------|------|
| `POST` | `/api/sensors/reading` | ESP32からデータ受信 |
| `GET`  | `/api/sensors/devices` | デバイス一覧 |
| `GET`  | `/api/sensors/latest?device_id=<name>` | 最新値 |
| `GET`  | `/api/sensors/history?device_id=<name>&minutes=60` | 履歴 |
| `GET`  | `/api/sensors/stats?device_id=<name>&minutes=60` | 統計 |
| `WS`   | `/ws` | リアルタイムプッシュ |

### カメラ検知Webhook

`POST /api/camera/events` は、`server_for_esp32cam` からの人物検知イベントを受信します。
`camera_id` と `snapshot_relative_path` の組み合わせを冪等キーとして保存するため、同じ画像の再送は既存イベントをHTTP 200で返し、DB登録とWebSocket通知を重複実行しません。初回登録はHTTP 201です。

起動時には既存のカメラ検知イベントにも冪等キーをバックフィルします。同一画像の過去重複レコードは削除せず、最初に登録されたレコードだけを再送判定の対象にします。

旧送信元などで `snapshot_relative_path` を省略または空文字にしたリクエストは後方互換のため受け付けますが、イベントを一意に識別できないため重複排除されません。DB登録後のWebSocket通知はbest-effortであり、失敗時はログに記録してHTTP成功を返します。dashboardは必要に応じてGET APIで再取得してください。

## ESP32 側の設定

`esp32/dht-wifi-poster/dht-wifi-poster.ino` を Arduino IDE で開き、以下を編集:

```cpp
const char* WIFI_SSID  = "your-wifi-ssid";
const char* WIFI_PASSWORD = "your-wifi-password";
const char* SERVER_URL = "http://raspi-server.local:8000/api/sensors/reading";
const char* DEVICE_ID  = "living-room";  // ← 好きな名前をつける
```

POSTするJSONフォーマット:
```json
{"device_id": "living-room", "temperature": 25.3, "humidity": 60.5}
```

## セットアップ (Raspberry Pi)

```bash
git clone https://github.com/1222-takeshi/raspi-iot-server.git
cd raspi-iot-server
bash deploy/setup.sh
sudo systemctl start raspi-iot-server

# ブラウザで確認
# http://raspi-server.local:8000
```

### systemd移行とログ保持

受信サービスの標準出力・標準エラーはjournaldへ集約します。永続journalを有効にし、セットアップ時にホスト全体のjournalへ次の上限を設定します。

- 永続journal: 200 MBまで
- `/run`上の一時journal: 50 MBまで
- 空き容量: 1 GBを確保
- 保持期間: 14日

設定ファイルは `/etc/systemd/journald.conf.d/zzz-raspi-iot-server.conf` に配置します。systemdの辞書順で既存の `size.conf` より後に適用し、単一値の上限設定を確実に有効化するためです。

既存環境で `setsid/nohup` による受信プロセスを運用している場合は、リポジトリ更新後に次のスクリプトでsystemdへ切り替えます。スクリプトは対象リポジトリのuvicornプロセスだけを停止し、ポート8000の非対象プロセスを検出した場合は停止せず中断します。systemd起動またはhealth確認に失敗した場合は、切替前に動作していたlegacyプロセスを復旧します。

```bash
sudo bash deploy/migrate-to-systemd.sh --dry-run
sudo bash deploy/migrate-to-systemd.sh
sudo systemctl is-active raspi-iot-server
curl -fsS http://127.0.0.1:8000/health
sudo journalctl -u raspi-iot-server -n 50 --no-pager
```

切り替え後は `/tmp/iot-server.log` へ新たに書き込みません。旧ログは確認・退避後、不要になった時点で管理者が削除してください。journalの使用量は次で確認できます。

```bash
journalctl --disk-usage
```

切り替えに失敗してlegacy復旧も失敗した場合は、まず `sudo journalctl -u raspi-iot-server -n 100 --no-pager` で原因を確認し、次のコマンドでサービスとポートを確認します。受信機能とSQLiteを確認したうえでのみ追加の復旧操作を行ってください。

```bash
sudo systemctl status raspi-iot-server
sudo ss -ltnp 'sport = :8000'
curl -fsS http://127.0.0.1:8000/health
```
