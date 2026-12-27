# TaskHub #931 Phase 3-B2: ローカル原作ファイル取得

## 対象範囲とB1連携

このphaseでは、明示したローカルファイルだけを取得する関数を追加する。呼出側は`Path`、初期化済みの`InternalArchiveSourceStore`、任意の許可rootを渡す。workflowはそのファイルを読み、既存B1の`store_source_bytes`へbytesとlocal provenanceを渡す。B1のschemaとstore public APIは変更しない。

AAArchive v7の`local_file` captureに合わせ、安定したsource metadata、import名、開始/終了timestamp、SHA-256で識別するraw artifactを記録する。canonical resolve後のpathをsource identityとする。同じpathとbytesの再取得はcaptureを再利用し、同じpathの新しいbytesはimmutableな別captureとして追記する。異なるpathで同じbytesを持つsourceは別々に保ち、B1のcontent-addressed raw artifactを共有する。canonical pathとbasenameをsource provenanceに保存する。

## pathとsizeの扱い

- 指定pathが存在し、regular fileとしてresolveできることを確認する。
- allowed rootが指定された場合、canonical file pathと読み込み後に再resolveしたpathがcanonical directory内にあることを確認する。許可root外へ解決されるsymlinkは拒否する。
- fileはread-onlyで開く。open前にsizeを確認し、store設定値と32 MiBの小さい方を超えたfileは拒否する。
- readは上限+1 byteまでに制限する。open handleのdevice、利用可能なinode、size、更新時刻をread前後に照合し、保存前に呼出pathも再resolveして確認する。
- empty fileとinvalid UTF-8を含む任意のbytesを受け付ける。

## 失敗時の動作とfilesystem境界

path、read、size、整合性の失敗はB1 store呼出前に発生する。B1のraw writeまたはmetadata保存が失敗した場合は既存storeのtransactionとrollback cleanupに委ねる。workflowはAAArchiveのDBを開かず、入力fileまたはそのworkspaceへ書き込まない。

portableなpath APIだけでは、検査とopenの間に祖先directoryやmount pointを差し替える悪意ある並行processへの完全なTOCTOU防止はできない。このworkflowはpath resolveとroot containmentを行い、resolve先をread-onlyでopenし、open handleをopen前のstatと照合する。read後にhandleを再確認し、保存前に呼出pathを再resolveする。悪意あるprocessが並行してfilesystemを変更できる環境でさらに強い防御が必要な場合、そのprocessが変更できないdirectoryに入力を置くこと。OS固有のhandle-relative openはこのphaseに含めない。

## 対象外

HTTP client、WordPress/board/thread adapter、classification、curation、API、MCP tool、GUI、production data migration、service restartは含めない。AAArchive reference checkoutはread-onlyで扱う。

## 検証

成功、再実行idempotency、source間raw dedup、同じsource pathのbytes変更、invalid UTF-8とempty input、size境界とoversizeの早期拒否、missing/directory/non-allowed/symlink escape、partial read失敗、B1 write rollback、AAArchive形式入力の不変、B1 metadata conflictをテストする。Windowsで必要な権限がなくsymlinkを作成できない場合、そのplatform testは理由付きでskipする。
