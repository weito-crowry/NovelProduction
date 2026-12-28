# TaskHub #952 Phase 3-B4: サイト別取得アダプター

## Scope

COREの純粋なサイトURL adapter層で、対応URLの識別・正規化とリンク対象解決を行う。HTTP要求はすべてPhase 3-B3の`acquire_http_url`へ渡す。成功captureのraw bytesはB1 storeへそのまま保存する。

明示seedは1回につき最大50件、リンク対象は既定100件・最大500件。取得順は入力順を保ち、リンクはHTML出現順にたどる。同じcanonical URLは最初の出現だけを取得する。遷移は`aggregator_index -> aggregator_article -> thread`と`board_index -> thread`に限定し、スレッドから先は探索しない。

1件の失敗後も後続対象を処理する。先行成功captureは保持し、失敗があれば`partial`または`failed`で返す。retryは行わない。未対応URLはB3へ渡さない。redirect、URL、IP、容量、timeoutのHTTP境界はB3のまま使う。

リンク解決は取得元HTMLのhrefだけを対象とし、ページ本文の解析・分類は行わない。相対URLにはB3のfinal URLを明示的な基準URLとして使う。HTMLの`base href`が有効なHTTP(S) URLなら基準として適用し、解決した各URLは対応adapterと次段seed kindで再確認する。HTML文字コードはHTTP charset、BOM、meta charset、UTF-8、検出結果の順にstrict decodeする。Shift-JISはCP932を候補に含める。文字コード変換はリンク抽出用で、capture rawには反映しない。

## 移植した対応表

| AAArchive adapter | 認識URL / seed kind | Phase 3-B4対象解決 |
| --- | --- | --- |
| `r401` | `rss.r401.net/yaruo/categories/<id>` / `aggregator_index` | item内の対応adapterで認識できる記事URL |
| `yaruobook` | `yaruobook.jp`または`www.yaruobook.jp`の`?cat=<id>` / `aggregator_index` | `#main`のentry-card記事URL |
| `yaruobook` | 同ホストの`?p=<id>` / `aggregator_article` | 記事root内の対応したらばthread URL |
| `fc2` | `yarucha.blog.fc2.com/blog-entry-<id>.html` / `aggregator_article` | 終端。既存adapterは取得対象リンクを追加しない |
| `fc2_yaruyarablog` | `yaruyarablog.blog.fc2.com/blog-entry-<id>.html` / `aggregator_article` | 記事root内で既存規則が対象とするたらばthread URL |
| `fc2_yaruonichijou` | `yaruonichijou.com/blog-entry-<id>.html` / `aggregator_article` | article outline内の対応たらばthread URL |
| `wordpress_yaruyarablog` | 対応する`web.archive.org`保存記事 / `aggregator_article` | `.aa`または`#single_body`内の対応たらばthread URL。navigation/comment領域を除外 |
| `shitaraba` | 対応hostのboard/storage URL / `board_index` | 出現順の対応thread URL |
| `shitaraba` | `read.cgi`または`read_archive.cgi` / `thread` | 終端 |
| `shaberup_wizdom` | `shaberup.xsrv.jp`のwizdom `read.cgi` / `thread` | 終端 |
| `yarufox` | 検証済み過去ログthread URL / `thread` | 終端 |

B1のseed kindは`aggregator_index`、`aggregator_article`、`board_index`、`thread`を維持する。`unknown`は既存B1/B3互換として残るが、B4の自動site adapterでは受け付けない。

## 今回移植しない項目

- 投稿境界・本文・日時・作者等の解析、分類、curation、episode復元。
- FC2記事のrelated episode/categoryリンク。リンク候補の意味判断や同じ作品への再帰探索はしない。
- R401 itemに載る未対応hostの任意URL。対応adapterで分類できないmirror等は取得しない。
- Yarufoxの`/FOX/`と`/FOX/kako/` navigation候補。AAArchiveではthreadからの候補リンクだが、現行adapter registryに対応index parserがない。
- その他のindex/thread page kind、API/MCP/UI、実データmigration、service restart。

## Verification fixtures

保存済みAAArchive fixtureのURL規則・source seed kind・対象リンク範囲を読み取り確認し、NovelProduction側にはequivalent fixtureとmock transportを置く。実サイトへはアクセスしない。B1/B2/B3のschemaとHTTP実装は変更しない。
