# NovelProduction 運用コマンド

このRunbookは、checkout内のローカル運用scriptを使う担当者向けです。コマンドはcheckoutのルートでWindows PowerShellから実行してください。

## 起動・停止・再起動

```powershell
& ".\scripts\ops\Manage-NovelProduction.ps1" -Mode Start
& ".\scripts\ops\Manage-NovelProduction.ps1" -Mode Start -ApiOnly
& ".\scripts\ops\Manage-NovelProduction.ps1" -Mode Stop
& ".\scripts\ops\Manage-NovelProduction.ps1" -Mode Restart
```

`Start`はAPI、続いてTunnel/MCPを起動します。`Start -ApiOnly`はAPIだけを起動します。`Stop`と通常の`Restart`はTunnel/MCP、APIの順に停止し、起動時はAPI、Tunnel/MCPの順です。Tunnel停止、API停止、API起動のいずれかが失敗した場合、後続段階は実行されません。Tunnel起動だけが失敗した場合、先に起動したAPIは稼働したままです。失敗表示には段階名と、後続動作を行わなかったことを含みます。

`Restart -ApiOnly`は、登録済みTunnelプロセスまたはTunnelのhealth port listenerが稼働中なら、プロセスや状態ファイルを変更せずに拒否します。Tunnelが停止済みで古い状態記録だけが残っている場合はその記録を整理し、APIだけを再起動します。Tunnelは起動しません。Tunnelも再起動したい場合は通常の`Restart`を使います。

通常の`Restart`は停止前に起動preflightを行います。API/Tunnel/Python等のruntime path、記録済みstaging acceptance、profile実行構成とcredential referenceの有無、対象portの所有者をread-onlyで確認します。preflightに失敗した場合、API/Tunnelの停止や状態ファイル更新は行いません。`Restart -ApiOnly`はTunnelが停止済みと確認してからAPI用のruntime pathとstaging acceptanceを確認します。profile検査をせず、稼働中Tunnelを停止する動作もありません。

停止時は「このコマンドで停止」と、対象が既に停止していた場合の`SKIP`表示を区別します。記録されたPIDが別プロセスに再利用されているなど、実体のパスまたは開始時刻が記録と一致しない場合は停止せず、状態も消去せずに失敗します。

## Status

```powershell
& ".\scripts\ops\Manage-NovelProduction.ps1" -Mode Status
& ".\scripts\ops\Manage-NovelProduction.ps1" -Mode Status -StatusFormat MachineReadable
& ".\scripts\ops\Manage-NovelProduction.ps1" -Mode Status -StatusFormat Legacy
$LASTEXITCODE
```

既定のHuman形式は色付きの`PASS`、`FAIL`、`SKIP`、`INFO`を表示します。色が使えない環境でも各行に文字ラベルを残します。MachineReadableはJSON、Legacyは旧キー形式です。LegacyではAPI portが期待どおり使用中の場合も`API_PORT_FREE=False`になります。新しい出力に移行する場合は`API_PORT`の判定を使ってください。

総合状態と終了コードは次のとおりです。

| 終了コード | 総合状態 | 意味 |
| --- | --- | --- |
| 0 | `STOPPED` | 管理対象のAPI/Tunnelは停止し、対象portも空いている |
| 0 | `API_ONLY` | APIのhealthとローカルMCP read-only probeが成功し、Tunnelは停止 |
| 0 | `LOCAL_HEALTHY` | API/Tunnelのローカル診断、profile確認、別stdio子の`project_list`が成功 |
| 1 | `DEGRADED` | プロセス、port、health、profile、またはMCP実呼び出しで異常を観測 |
| 2 | `DIAGNOSTIC_UNAVAILABLE` | 必要な診断を完了できず、健全性を確認できない |

同じPowerShellセッションでの`$LASTEXITCODE`がStatusの終了コードです。別のPowerShellプロセスのOS終了コードとして受け取る場合は、次のように子プロセス内で伝播してください。

```powershell
powershell.exe -ExecutionPolicy Bypass -Command '& ".\scripts\ops\Manage-NovelProduction.ps1" -Mode Status -StatusFormat MachineReadable; exit $LASTEXITCODE'
```

## Statusが確認する範囲

Statusは状態ファイル、プロセス実体、listener所有者、profileの実行構成とcredential referenceの有無、APIのHTTP応答、Tunnelの`healthz`/`readyz`を読み取ります。credential値やproject本文は出力しません。ログの場所と、該当する場合は原因層・エラー分類を表示します。

profile inventoryのJSONは`profiles list --json`が返すレコード配列です。実測したclient contractでは各レコードに`name`と`path`があり、pathは絶対パスでした。inventory commandのworking directoryはcheckout root、Pythonによるinspectionは`MCP`をworking directoryとして起動し、profile pathを引用済みの個別argvとして渡します。profile内容はUTF-8で読み、credential値を出力しません。引数引用は空白と引用符を含むfixtureで検証しています。

以前のfresh Windows PowerShellでの失敗はprofileの欠損ではありませんでした。Windows PowerShell 5.1ではパイプ入力した`ConvertFrom-Json`がtop-level配列を一つの配列オブジェクトとして残し、PowerShell 7の結果と異なる選択になっていました。JSONを`-InputObject`で解析し、profile recordを明示的に列挙するよう修正しました。通常の新規`powershell.exe`からのStatusでも同じinventory recordを選び、profile検査できます。利用clientの実装sourceはcheckoutに含まれないため、契約の根拠はclientの`profiles list --help`と実測結果です。`--profile-dir`は明示的なoverrideとして提供されますが、通常運用はclientの既定profile directoryを使います。

API healthが成功した場合、MCP SDKを使う別のローカルstdio子プロセスを起動し、`initialize`、`tools/list`、read-onlyの`project_list`を実行します。この子は各MCP操作を最大10秒待ち、子プロセス全体は最大16秒で終了・cleanupします。このprobeは稼働中TunnelのMCPセッションを検査しません。ChatGPT経由の疎通は常に`EXTERNAL_CONNECTIVITY=NOT_CHECKED`です。Tunnel `readyz`のPASSだけで`project_list`やChatGPT接続の成功とは判定しません。

Statusとstdio `project_list`は診断用のread-onlyです。プロジェクト、小説Draft、DBへの書き込みは行いません。ログ出力はprobe子プロセス内で無効化します。Statusを実行しただけではサービスを再起動しません。

## Manager templateの再適用

`scripts/ops/Manage-NovelProduction.ps1.template`はGit追跡する汎用版です。staged data root、staging report、WebUI dist、state file name、旧checkout rootは`<CONFIGURE_...>`のplaceholderです。これらの値、migration runbook、profile/credential、実state fileはGit管理しません。稼働checkoutのManagerは引き続きローカルの未追跡ファイルです。

再適用時はtemplateから別名の候補ファイルを作り、5つのplaceholderをその端末の既存運用設定に合わせて置換してください。旧checkout rootはprofile commandに残っている場合だけ指定し、存在しない場合は空文字にします。既存Managerは直接上書きせず、変更前の退避を取ってください。候補をレビューしてからローカル運用scriptへ反映します。コード更新後は`powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\ops\tests\Run-OperationsTests.ps1`を実行してください。このテストは稼働ManagerとtemplateのPowerShell関数本体が一致すること、templateにmachine-specific absolute pathがないことを確認します。

## Status後に明示的な再起動を行う

サービス停止を伴うため、実際の再起動が必要なメンテナンス時だけ、次のコマンドを実行してください。

```powershell
& ".\scripts\ops\Manage-NovelProduction.ps1" -Mode Restart
$LASTEXITCODE
```

この操作はTunnel/MCPを先に停止し、その後APIを停止して、API、Tunnel/MCPの順に起動します。操作後のStatusがChatGPT外部経路を保証するものではありません。
