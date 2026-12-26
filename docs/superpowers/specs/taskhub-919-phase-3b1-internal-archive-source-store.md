# TaskHub #919 Phase 3-B1: 内部Archive source store

## 決定

Phase 3-BをB1/B2に分割する。B1はローカルfixture bytesを入力として、source metadataとraw bytesを独立して保存するCORE storeを提供する。B2で取得処理とadapterを加える。

B1にはHTTP client、URL処理、thread/WordPress/board取得、parse、classification、curation、API route、MCP tool、GUIを含めない。

## AAArchive参照checkoutで確認した契約

読み取り専用の参考checkoutは`D:\weito\Documents\src\codexapp\AAArchive`。

- `Workspace.init`はworkspaceごとのproject UUID、`archive.sqlite3`、`raw/`を所有する。`Workspace.open`は既存schemaを要求する。
- v7の`source_seeds`はworkspace/project内の整数source ID、project UUID、URL、seed kind、`created_at`を持ち、`(project_id, url)`がunique。kindは`aggregator_index`、`aggregator_article`、`board_index`、`thread`、`unknown`。
- `fetch_records`は取得種別（`http`/`local_file`）、requested/final URL、import名、開始/終了timestamp、response metadata、成功/失敗、成功時のartifact hashを持つ。失敗時はerror kindを持ち、artifactを参照しない。
- `RawStore`は`raw/<sha256>.bin`に保存する。同一bytesをdedupし、同じdirectory内の一時fileを書いてflush/fsyncした後、既存fileを上書きせず最終名を作る。既存bytesのsizeとhashを検証する。
- Site adapterはURLを認識して取得済みpageをparseする。B1はlocal fixture保存だけなのでadapterをimportしない。

AAArchive v7 schema全体は移植しない。B1では次段階に必要なsource metadata、取得timestamp、local import名、provenance、artifact参照を保存する。

## 保存場所と所有境界

明示path helperはworkspaceを次の位置に置く。

```text
<Novel data rootの親>/.novelproduction-internal-archive/workspaces/<workspace UUID>/
    source-store.sqlite3
    raw/<sha256>.bin
```

Novel data rootの隠しsiblingなので、Novel project discoveryの対象外であり、各`story.db`とも分離される。既存integrated-project registry DBとも分離する。内部DB名はAAArchiveの`archive.sqlite3`と変え、所有者を判別できるようにする。

新規workspaceは呼出側が`InternalArchiveSourceStore.initialize(...)`を明示的に実行した場合だけ作る。`open(...)`はSQLiteのcreate modeを使わず、directoryやDBを作成しない。`archive.sqlite3`を含むAAArchive workspaceを拒否する。未初期化の非空directoryも拒否する。API startup、project discovery、gateway、registryから初期化しない。

Phase 3-A gatewayはidentity検証専用のread-only adapterとして維持する。B1はgatewayやAAArchive checkout経由で書き込まない。

## schema version 1

内部の`source-store.sqlite3`はSQLite `user_version = 1`。tableは4つ。

| table | B1で保存する内容 |
| --- | --- |
| `workspace_metadata` | 内部workspace UUIDと作成timestamp。 |
| `sources` | store内source UUID、opaque source key、AAArchive seed kind、作成timestamp、JSON provenance、任意の元AAArchive identity。 |
| `raw_artifacts` | SHA-256 primary key、byte size、`raw/<sha256>.bin` relative path、作成timestamp。 |
| `source_captures` | local-file capture ID、内部source UUID、import名、開始/終了timestamp、raw artifact hash。 |

B1の`source_captures.source_kind`は`local_file`。失敗したnetwork requestやHTTP response fieldは取得機能とともにB2へ送る。

## ID、冪等性、integrity

内部sourceはstore内UUIDを持つ。既存AAArchive sourceの対応を保存するときは、元の安定workspace UUID、project UUID、`source_seeds.id`整数を一組で記録する。この3値を複合unique identityとし、source整数ID単体を全体uniqueとして扱わない。同じ整数IDを異なるworkspace/projectから対応付けても衝突しない。元source key、kind、timestamp、provenanceも保持する。

local fixtureでは`source_key`がsource metadata identityになる。同じidentityとmetadataの再登録は同じ内部sourceを返す。identityのmetadataが変わった場合はhistoryを上書きせずconflictにする。同じ`(source UUID, raw SHA-256)`のcaptureは一つに保つ。異なるsourceが同一bytesを持つ場合はsourceごとのcaptureを作り、一つのraw artifactを共有する。B1はUTF-8 decodeせずbyte列をそのまま保存・返却する。

payload上限は標準32 MiBで、storeごとに下げられる。hash計算やwriteより先にsizeを検査する。source metadataとraw artifact参照は一つのSQLite transactionでcommitする。raw fileは`raw/`内にstageし、上書きせずcontent-addressedな最終名を作る。metadata transactionが失敗したらrollbackし、その操作で作ったraw fileにcommitted referenceがない場合は削除する。既存fileのsize/hash不一致時は上書きせずintegrity errorにする。

## B1受入確認

複数source、hash dedup、元IDのscope、冪等metadata、再open後のread、破損raw拒否、一時file途中失敗とDB rollback cleanup、size上限、binaryの完全保持、明示初期化、Novel project discovery外の配置をテストする。既存Registry/APIテストでPhase 3-Aとlegacy API契約も確認する。

## rollbackと次段階

B1の差分は新規内部workspaceとCORE codeだけ。rollbackではbranch上のB1 code/test/specを戻す。AAArchive workspace、registry data、story database、project discoveryには触れない。本変更からproduction storeを初期化しない。

B2ではlocal-file acquisition workflowを先に扱い、その後の小段階としてHTTP/site adapterを追加できる。追加時はAAArchiveのURL validation、redirect、timeout、retry、response sizeの契約を個別に具体化する。classification/curationはPhase 3-Cの範囲に置く。
