# Sakura protocol v2(DTLS 1.2 PSK)

Pi(送信側・DTLSクライアント)とESP32-C5(受信側・DTLSサーバー)の間の通信です。UDP上の **DTLS 1.2** で運び、アプリメッセージは DTLS レコード1つに1つ入れます。v1(20 bytes の平文 UDP)は廃止しました。互換経路やダウングレードはありません。

## 輸送路(DTLS)

| 項目 | 値 |
|---|---|
| バージョン | DTLS 1.2 のみ(1.0 と 1.3 は拒否) |
| 暗号スイート | `TLS-PSK-WITH-AES-128-GCM-SHA256` のみ |
| 認証 | 事前共有鍵(PSK, 32 bytes)と identity。受け付けるオペレータは1人(identity は1つ) |
| cookie | 必須(HelloVerifyRequest)、有効期限5秒。送信元を偽装した ClientHello では状態を持たない |
| リプレイ防止 | DTLS の anti-replay を有効にする。加えてアプリの連番が厳密に増えること |
| ハンドシェイク再送 | 200ms〜1600ms。2秒で完了しなければ破棄する |
| 無通信の期限 | 受信側は確立済みセッションで5秒間受信が無ければ閉じる |

- 受信側が持つのは、確立済みセッション1つとハンドシェイク中1つだけです。新しいハンドシェイクは **完了してから** 確立済みと入れ替えます。途中で止まったハンドシェイクでは、今のセッションは切れません。
- 500ms より長引いているハンドシェイクは、**正しい cookie を持つ** 新しい ClientHello に枠を譲ります(正規の PSK ハンドシェイクは数十msで終わります)。枠が使用中の間、cookie を持たない ClientHello には HelloVerifyRequest だけを返します(状態は残しません)。
- 確立済みセッションへは、平文(epoch 0)の ClientHello レコードを含む datagram を渡しません。ほかの平文レコード(最終フライトの再送に含まれる ClientKeyExchange など)は渡します。
- 確立済みの相手と同じ送信元(IP とポート)からは、新しいハンドシェイクを受け付けません。送信側は張り直すたびに新しい送信元ポートを使います。送信元ポートを固定したクライアントが異常終了して同じポートで張り直すと、受信側の無通信期限(5秒)まで確立できません。
- 認証できない datagram は黙って捨てます。安全状態も受信期限も変えません。対象は、復号・改ざん検出に失敗したもの、リプレイ、知らない identity、鍵違いです。
- 送信側は、ハンドシェイクが進まない・失敗した・相手が閉じた場合に、新しい送信元ポートで張り直します。STATUS が3秒届かない場合も張り直します。

## アプリメッセージ

ネットワークバイト順(big endian)。先頭は共通で `type`(1) と `version`(1) = 2 です。C++ 構造体のメモリを直接送ることはしません。

### COMMAND(Pi→ESP, type=1, 19 bytes)

| offset | bytes | 型 | 内容 |
|---|---|---|---|
| 0 | 1 | uint8 | type = 1 |
| 1 | 1 | uint8 | version = 2 |
| 2 | 4 | uint32 | sequence(セッションごとに1から、送るたびに1増える) |
| 6 | 1 | uint8 | action: DISARM=0 / ARM=1 / DRIVE=2 / STOP=3 |
| 7 | 4 | IEEE754 binary32 | vx |
| 11 | 4 | IEEE754 binary32 | vy |
| 15 | 4 | IEEE754 binary32 | wz |

`vx/vy/wz` は有限値 -1..+1 の正規化要求です。向きは +X 前進、+Y 左、+wz 反時計回りです。実機で設定した m/s・rad/s 上限をファームウェアで乗算してから運動学へ渡します。DRIVE 以外は3軸すべてゼロが必須です(-0 もゼロとして認めます)。

- sequence がそのセッションで受けた最大値以下なら、ネットワーク上の順序入れ替わりとみなして捨てます(FAULT にはしない)。wrap は許しません。使い切る前に送信側がセッションを張り直します。
- 認証済みで長さ・version・action・値が不正な COMMAND は FAULT です。受信期限は更新しません。

### STATUS(ESP→Pi, type=2, 8 bytes, 1Hz)

| offset | bytes | 型 | 内容 |
|---|---|---|---|
| 0 | 1 | uint8 | type = 2 |
| 1 | 1 | uint8 | version = 2 |
| 2 | 4 | uint32 | counter(セッションごとに1から) |
| 6 | 1 | uint8 | state: DISARM=0 / ARMED=1 / STOP=2 / FAULT=3 |
| 7 | 1 | uint8 | flags: bit0 Wi-Fi、bit1 CAN、bit2 全C620のフィードバック、bit3 インターロック |

確立済みセッションにだけ送ります。「モータOK」の定義は、CAN 健全(bit1)かつ全C620のフィードバック有効(bit2)です。Pi は counter がそのセッションの最大値以下のものを捨てます。情報用で、受信側の制御・安全判定には使いません。

### CONFIG_SET(Pi→ESP, type=3, 7 + 5n bytes)

| offset | bytes | 型 | 内容 |
|---|---|---|---|
| 0 | 1 | uint8 | type = 3 |
| 1 | 1 | uint8 | version = 2 |
| 2 | 4 | uint32 | request_id |
| 6 | 1 | uint8 | n(1〜8) |
| 7+5i | 1 | uint8 | param_id |
| 8+5i | 4 | IEEE754 binary32 | value |

| param_id | 名前 | 範囲(両端を含む) |
|---|---|---|
| 1 | 速度PIの比例ゲイン `kp` | 0〜20 |
| 2 | 速度PIの積分ゲイン `ki` | 0〜10 |

番号は末尾に追加します。調整値ブランチ(電流上限・速度割合・slew)は3以降を追加してください。範囲は受信側(`platform/protocol/protocol.hpp`)の値が正です。

### CONFIG_ACK(ESP→Pi, type=4, 7 bytes)

| offset | bytes | 型 | 内容 |
|---|---|---|---|
| 0 | 1 | uint8 | type = 4 |
| 1 | 1 | uint8 | version = 2 |
| 2 | 4 | uint32 | request_id(要求と同じ) |
| 6 | 1 | uint8 | result: APPLIED=0 / OUT_OF_RANGE=1 / NOT_DISARMED=2 / UNKNOWN_PARAM=3 / MALFORMED=4 |

## 認可(単一オペレータ)

- 受け付ける identity は1つ、セッションも1つです。新しいセッションが確立したとき、ARMED なら FAULT にし、ニュートラル確認を取り消します。新しいセッションの中で、改めて DISARM→ARM が必要です。
- CONFIG_SET は **DISARM 中だけ** 受け付けます。それ以外は NOT_DISARMED で、値は変えません。全項目を検査し、1つでも範囲外・未知・重複があれば何も反映しません。
- 設定変更の要求と結果は、受信側のシリアルへ監査ログとして出します。
- 設定変更の要求では FAULT になりません。
- Pi は、`--param` で指定した設定が APPLIED になるまで ARM しません。拒否された場合は ARM しません。新しいセッションでは(受信側の再起動に備えて)送り直します。

## 再許可

起動時は DISARM です。ニュートラル DISARM の受信後に、別パケットの明示 ARM が来た場合だけ ARMED になります。STOP と FAULT は ARM を直接受け付けません。まずニュートラル DISARM、その後に ARM が必要です。通信の回復やセッションの確立だけでは再許可しません。健康状態が不成立なら、DISARM を受信しても FAULT を解除しません。

## 時間

初期送信周期は 50Hz、受信期限は 180ms(受信側の単調時計)、CAN feedback の期限は 100ms です。いずれも実機検証が必要な初期値です。`Safety.timeout_ms` / Python の `Safety(timeout=...)` で変更できます。入力イベントが無い静止時も周期送信します。送信停止は受信側の周期 tick で検出します。

## 共有ベクタ

`golden_vectors.json` はアプリメッセージ(DTLS の内側の平文)のベクタです。Python が直接読み、C++ は CMake 時に同じ JSON から fixture を生成して照合します。DTLS そのものは、C++ のテスト(`tests/host/security_test.cpp`)と、Python クライアント⇔C++ 受信側の相互接続テスト(`tests/test_security.py`)で検証します。
