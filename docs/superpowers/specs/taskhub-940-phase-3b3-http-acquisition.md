# TaskHub #940 Phase 3-B3: HTTP原作取得基盤

## Scope

COREに、明示された単一URLをHTTP(S) GETで取得してInternal Archive Source Storeへ保存する独立serviceを追加する。サイト固有adapter、thread探索、parse/classification/curation、API/MCP/GUI、実データ移行、service restartは含めない。

## Capture contract

- `source_key`はfragmentを除いた正規化URL。sourceの`provenance_json`には取得種別とrequested URLを保存し、source作成後は不変とする。
- 成功した2xx responseのbodyをraw artifactとして保存する。rawはHTTP `Content-Encoding`をgzip/deflateからbounded decodeしたentity bytesであり、文字コード変換、HTML parse、正規化はしない。
- 保存上限はstore limitと32 MiBの小さい方。Content-Lengthで先に拒否し、wire bodyとdecoded bodyの両方を上限+1で検出する。圧縮展開も同じ上限を使う。
- captureにはsource kind、requested/final URL、status、Content-Type、開始/終了時刻、content-addressed artifactを記録する。Content-TypeがないresponseはNULLを保存する。
- 同一URLと同一bodyは既存captureを再利用する。同一URLの変更bodyは追加captureとし、別URLの同一bodyはraw artifactを共有する。
- 非2xx、timeout、redirect拒否、サイズ超過、decode失敗、途中切断はstoreを呼ばず、successful capture/rawを残さない。B1にはfailure fetch-record表がないため、failure履歴はこのphaseでは保存しない。

## HTTP boundary

- URLはHTTPまたはHTTPSのみ。userinfo credentialsを拒否する。各requestはGETのみで、timeoutとredirect上限を明示する。
- TLSは標準CAとhostname検証を使う。環境proxy設定は参照しない。
- request前にDNS全回答を検査し、global public address以外が1つでもあれば拒否する。redirectごとにscheme、URL、hostの公開性を再検査し、検査したIPへ直接接続する。redirect上限は5。
- resolverはOS `getaddrinfo`を使い、DNSSECを検証しない。接続先IPは検査後にpinするためDNS rebindingで別IPへ再解決される隙間はないが、public IPから内部へ転送するnetwork/NATやOS resolverの完全性はこのservice単体では保証しない。将来APIへ公開する前に、同じURL/redirect検査と接続先pinningをAPI経路でも維持し、proxy設定の持込みを禁止し、network egress policyでprivate rangesを遮断する。
- 注入可能transportとresolverはmock/test用。production defaultはOS resolverと検査済みIPへの直結transport。将来APIへ公開する場合は、これら注入点を外部入力から指定できないようにする。

## Store compatibility and follow-up

B1 schema v1をv2へtransactional migrationし、既存local_file captureを同じID・path・metadataで維持する。B2のlocal_file保存契約は変更しない。後続phaseでfailure fetch recordやresponse headersの拡張が必要な場合は、そのphaseで契約を決める。サイト固有取得、探索、parse、curationは後続scope。
