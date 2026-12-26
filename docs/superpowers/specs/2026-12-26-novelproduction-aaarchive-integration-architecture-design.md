# NovelProduction と AAArchive の統合アーキテクチャ ADR

Date: 2026-12-26
Status: Accepted — TaskHub #908 Phase 1
Repositories: `weito-crowry/NovelProduction`, `weito-crowry/AAArchive`

## 1. 決定

NovelProduction を統合後も唯一のアプリケーションとして存続させる。AAArchive の既存機能を NovelProduction のモジュラーモノリス内部モジュールとして取り込み、既存の FastAPI を唯一の runtime data-access 境界として拡張する。MCP、CLI、React WebUI は FastAPI を呼び出し、各クライアントから SQLite を直接開かない。

Archive と Novel の保存単位は維持する。Archive は workspace ごとの `archive.sqlite3` と `raw/`、Novel は project ごとの `story.db` を所有する。これらを同一の物理 DB に統合することは要件にしない。

NovelProduction 所有の共通 Registry が新しい統合 UUID を発行し、Archive の既存 UUID と workspace、Novel の slug を対応付ける。Archive UUID と Novel slug の片方しか存在しない Registry entry も許容する。既存 ID は変更しない。

原作参照は固定された curation revision と参照先を含む不変 snapshot として保持する。原作の更新は既存 draft revision に自動反映せず、明示的な採用操作で新しい参照または draft revision に反映する。

DB 間の直接 SQL と単一 ACID transaction の仮定を禁止する。複数 DB への書込みが必要な操作だけ、操作 ID、進行状態、冪等な再開を持たせる。汎用分散 transaction 基盤は導入しない。

## 2. 目的と範囲

この ADR は、Archive と NovelProduction の統合に使う論理構造、データ所有境界、識別子と出典履歴、互換性、バックアップ、移行の順序と受入条件を定める。Phase 1 はこの設計文書の反映までとし、実装、DB migration、設定変更、サービス再起動、実データ移行は後続 Phase の範囲とする。

設計判断と実装詳細を分ける。後続 Phase で決める schema、API route、package path、移行スクリプト形式などは、本 ADR の論理決定を変えずに具体化する。

## 3. 根拠と前提

- NovelProduction の既存 accepted design `docs/superpowers/specs/2026-08-28-novelproduction-webui-architecture-design.md` は、CORE/API/MCP/WEBUI の責務を分け、FastAPI を唯一の runtime data-access entry point とする。既存 MCP は API adapter、WEBUI は React + Vite である。本 ADR はこの方針を維持して Archive を加える。
- NovelProduction の設計確認基点は `7258a712e046f4f800e84b159c1fcbdb3e3985a1`。`API/src/novel_api/app.py`、`API/src/novel_api/project_registry.py`、`CORE/src/novel_core/database.py` が FastAPI、project directory、migration/SQLite 所有の既存境界を示す。
- AAArchive の設計確認基点は `2aa764fedbebaa4f09f4d67be94deeb6acb89481`。`src/aaarchive/workspace.py` は workspace ごとの `archive.sqlite3` と `raw/`、`src/aaarchive/mcp/projects.py` は実行時に列挙する `root_id`、`src/aaarchive/curation/schema.py` は immutable curation revision、`src/aaarchive/curation/novel_export.py` は export schema と原作レス番号の参照を示す。
- 現在の稼働 root、実 DB/raw の整合性、未追跡の運用資料、調査基点以後の AAArchive remote、実データ検証結果は、この論理設計の成立条件ではない。後続の移行・検証 Phase で確認する。

## 4. モジュールと責務

| モジュール | 所有責務 | 境界 |
| --- | --- | --- |
| API / FastAPI | runtime の読み書き入口、認証と既存 root 許可境界、API schema、service 呼出し | すべての runtime client が通る唯一の data-access 境界 |
| Registry | 統合 UUID、Archive workspace/UUID、Novel slug の対応、必要な統合操作状態 | NovelProduction が所有。実際の保存形式は後続詳細設計 |
| Archive | acquisition、parse、curation、archive 内の参照・export、raw artifact 管理 | Archive workspace とその DB/raw を所有する service 経由で扱う |
| Novel / CORE | project、story、draft revision、Novel 固有の履歴と validation | project ごとの `story.db` を所有する service 経由で扱う |
| MCP | MCP tool 入出力と API client | Archive/Novel の DB を直接開かず API を呼ぶ |
| CLI | 既存コマンド互換の adapter と運用コマンド | 統合後の runtime read/write は API を呼ぶ |
| WEBUI | 既存 React UI の Archive/source selection と Novel authoring の表示・操作 | API client として拡張し、DB access を持たない |

Archive は NovelProduction 内部モジュールとして配置する。内部 package の正確な directory 名や code ownership の細分化は後続設計で決める。Archive と Novel の repository/service は各々の DB にだけ SQL を発行し、相手側 DB への接続情報や SQL を持たない。

## 5. 保存単位と識別子

### 5.1 既存の保存単位

- Archive: workspace ごとに `archive.sqlite3` と `raw/` を保つ。workspace の移動や root path の変更を理由に DB 内の既存 UUID を書き換えない。
- Novel: project ごとに `data-root/<project_id>/story.db` を保つ。複数 project の story data を一つの DB に移すことを統合条件にしない。
- Registry は NovelProduction が所有するが、その物理 DB を Archive DB または story DB と同一にするかは要求しない。Registry の選択は Archive/Novel の所有 DB を変えない。

### 5.2 Registry identity

Registry entry は NovelProduction が新しく発行する統合 UUID を主 identity とする。entry は次の参照を持つ。

| 参照 | Registry での意味 |
| --- | --- |
| 統合 UUID | NovelProduction が発行し Registry entry を指す永続 identity |
| Archive 参照 | 安定 workspace 識別子と Archive の既存 UUID の組 |
| Novel 参照 | Novel project slug |

Archive 参照は workspace を含む複合 identity とする。同じ Archive UUID が異なる workspace に存在しても衝突させない。安定 workspace 識別子は Registry 管理の永続値とし、root path の変更で変えない。AAArchive の `root_id` は root の列挙順で作られる実行時 selector なので、永続 identity として保存しない。

Registry entry は Archive 参照のみ、Novel 参照のみ、または両方を持てる。片側が後から追加されても既存側の ID を置換しない。DB 内 PK と原作の投稿番号は別概念として扱う。原作レス番号や `original_post_number` を DB row ID、Archive UUID、または Registry UUID に転用しない。

### 5.3 原作参照 snapshot と draft revision

原作参照は参照先を後から再解決するだけの locator ではなく、作成時点の出典と必要内容を含む不変 snapshot とする。snapshot が保持する参照情報は少なくとも次のとおり。

- Archive workspace の安定識別子と project/archive UUID
- acquisition/parse/curation run の識別子
- 固定した curation revision
- episode、curated item、post の各識別子または原作番号
- source URL または source key
- snapshot 化した内容と、その内容を照合する hash

snapshot に必要内容を保存し、旧 curation revision やその DB row が整理・消失しても、既存 draft の出典を復元できるようにする。後続 schema では、原作本文の必要範囲、表示用 metadata、正規化内容、hash の各保存位置を具体化する。

Novel の draft revision は原作 revision から独立して存続する。新しい curation revision や source content ができても既存 draft の本文、source snapshot、revision chain は自動更新しない。利用者が明示的に採用した場合のみ、新しい draft revision または出典採用記録を作る。採用操作は対象 snapshot と結果 revision を追跡できる形にする。

## 6. API と既存互換性

統合後の runtime data access は FastAPI に集約する。MCP、CLI、React WebUI は API 経由で操作し、Archive や Novel の SQLite に直接接続しない。API は既存の authentication と root 許可境界を引き継ぎ、統合のために別の権限モデルへ置き換えない。

移行中は既存利用者の互換性を維持する。切替前に既存直接 SQLite MCP を止めたり、現行 MCP/export 契約を書き換えたりしない。統合後の Archive MCP も API adapter とする。切替と受入が済んだ時点で初めて直接 SQLite MCP を廃止する。

| 既存機能 | 移行中・統合後の維持内容 |
| --- | --- |
| Archive MCP/export | schema v1、既存 tool shape と応答 byte 上限を維持する。現行の 60 KiB 応答上限は、分割や省略 marker を含む既存契約として扱う |
| Archive CLI | 既存 command と引数の互換性を移行中維持し、統合後の read/write は API adapter を通す |
| Archive acquisition/parsing | 既存の対応 source と parse/curation workflow を維持する |
| WordPress | 取得と解析を対象とし、汎用 CMS 管理機能へ範囲を広げない |
| Narou export | 既存 export を継続して提供する |
| Novel MCP/authoring | 現行 API 経由の機能、project ごとの draft history と story data を維持する |
| React WebUI | 現行機能を維持し、Archive source selection と出典付き draft 編集を追加できる構造にする |

機能対応の細かな API versioning や alias は後続 Phase で定める。既存 schema v1 と byte 上限を Phase 1 で拡大する決定はしない。

## 7. DB 所有と複数 DB 操作

各 DB は所有 service が接続、migration、transaction、query を担当する。Archive service は `archive.sqlite3` と `raw/`、Novel service は各 `story.db`、Registry service は Registry data を所有する。別 service の DB へ SQL を発行するコードや、複数 DB を join する runtime query は作らない。

単一 DB 内の操作は、その DB 所有 service の transaction に収める。複数 DB に書き込む必要がある操作に限り、呼出し側が操作 ID と状態を記録し、同じ ID で安全に再開できるよう各書込みを冪等にする。途中失敗時は状態を読み直して未完了部分から再開する。読み取りだけの原作参照や、Novel DB だけに保存する draft 操作に分散基盤を導入しない。

統合 migration は既存 migration の履歴を再生する手段にしない。特に NovelProduction の `CORE/migrations/005_structured_drafts.sql` には既存 `drafts` を削除して再作成する SQL がある。統合移行で migration 005 を既存 DB に再実行せず、後続の新しい migration と明示的な data migration を使う。適用履歴と実 DB 状態を Phase 6 の移行リハーサルで確かめる。

## 8. Backup と restore

backup set は Registry data、各 workspace の `archive.sqlite3` と `raw/`、各 Novel project の `story.db` を同じ manifest でまとめる。manifest は backup set ID、対象の役割と安定識別子、各 file の相対位置、size、hash、schema/migration version を対応付ける。Archive raw artifact の hash と実 file hash も照合できるようにする。

取得中は書込みを停止するか、全対象が同じ整合性境界に属する copy を取る。manifest と各 file hash の一致を確認してから backup set を確定する。個々の DB backup だけを別時点のまま一つの整合 backup とみなさない。

restore rehearsal は本番データを上書きしない stage 先で行う。少なくとも次を確認する。

- 全 file の hash、size と manifest の一致
- SQLite `integrity_check` と `foreign_key_check`
- schema/migration 履歴と DB 所有先の対応
- Registry の Archive/Novel 参照解決
- curation revision から snapshot に保存した内容までの出典整合性
- Archive raw file と DB metadata の hash/size 対応
- Novel project の draft revision chain と保持件数

restore 方式、manifest の wire format、backup 保管先は後続詳細設計と移行 rehearsal で確定する。ここでは複数 DB/raw を共通 manifest と hash で整合させ、stage restore で検証する論理契約を確定する。

## 9. 段階移行と受入条件

| Phase | 依存 | 成果と受入条件 |
| --- | --- | --- |
| 1. 統合アーキテクチャ ADR | Phase 0 の調査結果と承認済み仕様 | 統合先、責務、API 境界、保存単位、Registry、snapshot、互換性、backup、8段階の依存と rollback 条件を本 ADR に記録する。実装へ進む判断に必要な論理決定が揃う |
| 2. Registry | Phase 1 | 新規統合 UUID、安定 workspace 識別子、Archive UUID、Novel slug の対応を保存し、片側のみの entry を扱える。既存 ID を変更せず、root path/root_id 変更後も workspace identity が維持される |
| 3. Archive 内部化 | Phase 2 | Archive の既存 acquisition、parse、curation、raw と export を NovelProduction 内部 module/service として提供する。workspace ごとの `archive.sqlite3` と raw を維持し、既存 MCP/CLI 互換を維持する |
| 4. 原作・draft 連携 | Phase 3 | 固定 curation revision と source/item/post/hash を含む snapshot を保存し、旧 revision が利用不能でも必要な出典内容を表示できる。draft revision は独立し、原作更新だけでは既存 draft が変化しない |
| 5. API/MCP/GUI 統合 | Phase 2–4 | FastAPI が唯一の runtime data-access 境界となり、MCP、CLI、React WebUI が API を使う。API 認証/root 許可境界と既存 v1/byte/CLI/Narou 契約が維持される |
| 6. データ移行 rehearsal | Phase 2–5 | 実データ変更前に backup manifest/hash を作成し、stage copy と restore を行う。migration 005 を再実行せず、操作 ID による再開を含めて migration 手順を繰り返し検証できる |
| 7. 実データ検証 | Phase 6 | 実データについて DB/raw の整合、各 ID/Registry link、snapshot 出典、draft history、export/client 互換を照合し、差異を記録して解決する。backup restore 検証も記録する |
| 8. 切替・旧サービス廃止 | Phase 7 | 検証済み API へ利用者と書込み先を切り替える。既存機能と権限境界を確認し、旧サービスを廃止する。切替期間の rollback 条件と戻し方を rehearsal 済みの手順で実行できる |

各 Phase の実装計画は、ここに定めた依存を満たす順序で進める。後続 Phase は独立した TaskHub 作業として記録し、本 ADR に Phase 0 の再調査結果を要求しない。

## 10. 切替と rollback 条件

切替の対象は FastAPI API と、API に接続する MCP/CLI/WebUI の routing である。移行 rehearsal と実データ検証で、backup manifest/hash、DB integrity/FK、Registry mapping、snapshot と draft history、既存互換が確認できた後に切り替える。Archive と story の物理 DB を統合する操作は切替条件に含まない。

次のいずれかがあれば切替を戻す。

- DB/raw の manifest hash、件数、migration history が移行前後で説明できない差を持つ
- Registry mapping、固定 curation revision、snapshot hash/内容、draft history の参照が欠落または誤対応する
- API を通した既存機能、authentication、root 許可境界、schema v1/byte 上限/CLI/Narou export の契約が満たされない
- stage restore または実データ検証で記録した不整合を切替前に解消できない

切替前の rollback は既存 service/routing に戻す。切替後に新しい書込みが発生している場合、書込みを止め、操作 ID と revision/snapshot を照合して新規書込みの扱いを確定してから戻す。新側の write を無視した DB 上書き restore はしない。旧サービスと既存直接 SQLite MCP は切替確認まで利用可能な状態で保持し、切替確認が完了した後に廃止する。

## 11. 後続詳細設計と未確認事項

次は論理設計の未決項目であり、Phase 1 を止める条件ではない。

- Registry の物理保存先、table/schema、slug rename 表現
- Archive module の最終 package path、内部 service API、FastAPI route/schema version
- snapshot に保存する本文範囲、metadata、hash algorithm と revision lineage table の形
- 複数 DB 書込み操作の対象、状態値、再開 API/CLI、operation record の保存場所
- backup manifest の具体的な wire format、copy tool、保管先、retention
- migration 005 の実 DB 適用履歴と、実稼働 root/DB/raw の現状
- 調査基点以後の AAArchive remote 差分、未追跡運用資料との手順整合、各 Phase の実データ/受入検証結果

これらは対応する後続 Phase の設計・rehearsal・検証で確定する。現在の稼働状態や未確認の運用実態を、今回の論理的な統合方針の追加承認 gate にしない。

## 12. Phase 1 で実施しないこと

この ADR の反映では application code、migration、database、runtime configuration、service process、実データを変更しない。テストや稼働環境 acceptance も行わず、文書差分の確認のみを行う。
