# Phase 3-C1 AAArchive投稿parser対応表

Date: 2026-12-28
TaskHub: #953
Source: `weito-crowry/AAArchive` commit `2aa764fedbebaa4f09f4d67be94deeb6acb89481`

## 対応する入力形式

入力はB1のcapture IDから取得する。captureのseed kindとURLがB4のsite classifier、下表のparserに一致し、B1の`read_raw(sha256)`がサイズとSHA-256を再確認した場合に解析する。

| B4 site ID | AAArchive parser ID / revision | seed kind | 入力形式 |
| --- | --- | --- | --- |
| `shitaraba` | `shitaraba` / 3 | `thread` | `jbbs.shitaraba.net`と`jbbs.livedoor.jp`のread/archive thread page |
| `shaberup_wizdom` | `shaberup_wizdom` / 1 | `thread` | `shaberup.xsrv.jp`のwizdom read.cgi thread page |
| `yarufox` | `yarufox` / 1 | `thread` | `yarufox.sakura.ne.jp/FOX/kako/...`の確認済みarchive thread page |
| `yaruobook` | `yaruobook` / 1 | `aggregator_article` | `yaruobook.jp/?p=<number>`の記事本文 |
| `fc2` | `fc2_yarucha` / 2 | `aggregator_article` | `yarucha.blog.fc2.com/blog-entry-<number>.html` |
| `fc2_yaruyarablog` | `fc2_yaruyarablog` / 1 | `aggregator_article` | `yaruyarablog.blog.fc2.com/blog-entry-<number>.html` |
| `fc2_yaruonichijou` | `fc2_yaruonichijou` / 1 | `aggregator_article` | `yaruonichijou.com/blog-entry-<number>.html` |
| `wordpress_yaruyarablog` | `wordpress_yaruyarablog` / 1 | `aggregator_article` | AAArchive classifierが認識する`web.archive.org`上の`yaruyarablog.com`記事capture |

`board_index`と`aggregator_index`は投稿本文parserの入力ではないため、解析成功の空結果に変換せず`UnsupportedPostFormatError`にする。対象はShitaraba board index、Yaruobook category index、R401 index、および未対応URL・seed kindである。B2 local-file captureは現在seed kindが`unknown`でURLもないため、このparserの入力に含めない。

## 保存するAAArchive契約

AAArchiveの共通`PostObservation`をそのまま用い、投稿順ordinal、original numberとraw number、header、作者名、trip、email、日時raw/ISO、UID、本文、locator、deleted、body missing/state、投稿参照を保持する。本文はHTML entityと`br`だけを変換し、AAの全角空白、NBSP、tab、末尾空白と改行をtrimしない。

投稿参照はkind、表示文字列、URL、target board/thread/numberを順序付きで保存する。ParsePageのsource link候補、thread/article identity、titleもrunに付随する。adapter diagnosticsとdecoder diagnosticsは順序、code、severity、reference、messageを保存する。CP932/Shift-JIS、BOM、HTTP charset、HTML meta、UTF-8、検出encodingの優先順位とwarning codeはAAArchive decoder revision 2の契約を移植した。

| AAArchive schema/result | NovelProduction parse-only schema | 保存内容 |
| --- | --- | --- |
| `parse_records` | `parse_runs` | capture ID、raw SHA、seed kind、URL、parser ID/version、settings、page kind、title、encoding、status、record count |
| `post_observations`, `listed_posts` | `parsed_posts` | run内ordinalとPostObservation各field |
| `post_references` | `parsed_post_references` | 投稿参照とtarget field |
| `parse_diagnostics` | `parse_diagnostics` | AAArchive warning/errorの順序と意味 |
| parse-level source link candidates | `parse_source_links` | owner、順序、URL、purpose、表示文字列、target number |
| `thread_observations`, `article_observations` | `parse_runs.page_metadata_json` | thread identityまたはarticle observation |

AAArchiveのworkspace-global `posts` identity tableは作らず、original post numberを各parse runの投稿観測として保存する。Phase 3-C1はrun間の投稿統合やcurationを行わない。

## run identityと失敗時の扱い

run IDはcapture ID、raw SHA-256、seed kind、URL、parser ID/version、content type/charset、encoding override、decoder revisionを含む正規化JSONのSHA-256である。同一設定を再実行すると既存runを返す。capture bytes、parser version、または解析設定が変わると別runを作成し、旧runは更新しない。

成功またはpartial run、投稿、投稿参照、diagnosticsを専用`post-parse.sqlite3`の1 transactionで保存する。解析途中または保存途中で例外が起きた場合、runや投稿を残さない。AAArchive adapterがfailedを返した場合はdiagnostics付き`PostParseFailedError`を返し、失敗runは保存しない。成功した0件は`status=empty`、投稿がありwarning付きなら`status=partial`として区別する。

解析DBはB1 workspace内で明示初期化され、`PRAGMA user_version=1`を持つ。B1 `source-store.sqlite3`のschemaに解析tableを追加せず、AAArchiveの`archive.sqlite3`/rawとNovel projectの`story.db`は開かない。

## Phase 3-C1での差異

- 投稿を生成するthread/article pageだけを受け付ける。index parserは既存AAArchiveに残すが、index entryの移植はPhase 3-C1の対象外。
- failure runの履歴は保存しない。failure diagnosticsは呼出し時の例外に含める。
- 永続化先はB1 storeと分けた専用SQLiteで、AAArchiveの既存workspace DBへimport/writeしない。
- parser本文ロジックと共有post helperはAAArchive commit上のコードを移植し、import pathとHTTP URL helperをNovelProduction側に合わせた。site parser ID `fc2`だけは既存parser ID `fc2_yarucha`へ対応付ける。

Fixture parity testsはAAArchiveの`shaberup_wizdom_thread.html`、`yarufox_thread.html`、`yaruobook_article.html`、`fc2_yaruyarablog_article.html`、`fc2_yaruonichijou_article.html`、`wordpress_yaruyarablog_entry1.html`を再利用する。Shitaraba重複番号・欠損本文とCP932/UTF-8の補助入力は小さなテストHTMLで確認する。
