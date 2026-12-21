# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The ``description-no-when`` check reads the "when" cue of each language, not English only (A10)."""

from __future__ import annotations

from pathlib import Path

import pytest

from dokimi.external import read_skill_manifest, review_skills, when_cues
from dokimi.external.validate import when_clause_found
from tests.growth_timing import GROWTH_LIMIT, growth
from tests.work_count import WORK_LIMIT, Tally, count_calls, count_pattern, work_ratio

# Real-looking descriptions: a native "when" clause, the way a skill author writes it in that language.
HAS_WHEN = [
    pytest.param("生成发布说明。当用户要求写 release notes 时使用。", id="zh-dang-shi"),
    pytest.param("提交代码前执行检查。何时使用：准备 PR 时。", id="zh-heshi"),
    pytest.param("提交代码前执行检查。使用场景：准备 PR 时。", id="zh-shiyong-changjing-colon"),
    pytest.param("Използвай, когато има релийз.", id="bg-kogato"),
    pytest.param("Verwende dies beim Erstellen eines Release.", id="de-beim"),
    pytest.param("用户提到某公司财报分析。", id="zh-yonghu-tidao"),
    pytest.param("审查 Python 代码的安全问题，适用于代码审查场景。", id="zh-shiyong-yu"),
    pytest.param("帮助撰写技术文档，在需要编写 README 的时候调用。", id="zh-de-shihou"),
    pytest.param("数据库迁移助手。用户说要迁移数据库时触发。", id="zh-shi-chufa"),
    pytest.param("报告助手。用户说要生成报告就调用。", id="zh-yonghu-shuo-alone"),
    pytest.param("解析报告。用户说要生成报告。", id="zh-yonghu-shuo-bare-cue"),
    pytest.param("報告助手。用戶說要生成報告就調用。", id="zh-hant-yonghu-shuo"),
    pytest.param("リリースノートを作成します。新しいタグを作る時に使用してください。", id="ja-toki-ni"),
    pytest.param("CI の失敗を分析します。ビルドが落ちた場合に使う。", id="ja-baai"),
    pytest.param("Dockerfile を最適化します。ビルドが遅いとき。", id="ja-toki"),
    pytest.param("ビルド時は警告します。", id="ja-build-toki-wa"),
    pytest.param("設定時に使用します。", id="ja-settei-ji-ni"),
    pytest.param("異常時に通知するスキル。", id="ja-ijou-ji-ni"),
    pytest.param("非常時に動くスキル。", id="ja-hijou-ji-ni"),
    pytest.param("固定時に使う。", id="ja-kotei-ji-ni"),
    pytest.param("一定時に実行するツールです。", id="ja-ittei-ji-ni"),
    pytest.param("ある時に使う。Git 履歴を整理するツールです。", id="ja-aru-toki-ni"),
    pytest.param("エラーが出た時は再実行してください。", id="ja-deta-toki-wa"),
    pytest.param("코드 리뷰를 수행합니다. PR 리뷰를 요청받을 경우 사용하세요.", id="ko-gyeongu"),
    pytest.param("배포 스크립트를 작성합니다. 릴리스가 필요할 때 사용합니다.", id="ko-ttae"),
    pytest.param("배포를 수행합니다. 실패할 경우 롤백을 요청하세요.", id="ko-gyeongu-hal-gyeongu"),
    pytest.param("GAS の一覧を取得する。「GAS 一覧」「スクリプト一覧」などで起動。", id="ja-de-kidou"),
    pytest.param("Genera notas de versión. Úsalo cuando se publique una versión.", id="es-cuando"),
    pytest.param("배포를 수행합니다. 트리거: 새 태그 생성.", id="ko-tritgeo-colon"),
    pytest.param("새 태그가 트리거되면 배포합니다.", id="ko-tritgeo-doemyeon"),
    pytest.param("배포를 수행합니다. 트리거 조건: 새 태그 생성.", id="ko-tritgeo-label"),
    pytest.param("Génère des notes de version. À utiliser quand une release est prête.", id="fr-quand"),
    pytest.param("Erstellt Release-Notizen. Verwende dies, wenn ein Release ansteht.", id="de-wenn"),
    pytest.param("Gera notas de versão. Use quando uma versão for publicada.", id="pt-quando"),
    pytest.param("Пишет отчёты о релизе. Используйте, когда нужно подготовить релиз.", id="ru-kogda"),
    pytest.param("Пишет отчёты, коли выходит релиз.", id="ru-koli"),
    pytest.param("Пишет отчёты всякий раз при публикации релиза.", id="ru-vsyakiy-raz"),
    pytest.param("Пишет отчёты каждый раз после публикации.", id="ru-kazhdy-raz"),
    pytest.param("Пишет отчёты при запуске сборки.", id="ru-pri-zapuske"),
    pytest.param("Genera informes cuándo se publica una versión.", id="es-cuando-accent"),
    pytest.param("Genera informes siempre que haya cambios.", id="es-siempre-que"),
    pytest.param("Genera informes cada vez que se publica una versión.", id="es-cada-vez-que"),
    pytest.param("Genera informes en caso de fallo del build.", id="es-en-caso-de"),
    pytest.param("Genera informes al usar esta herramienta.", id="es-al-usar"),
    pytest.param("Génère des notes lorsqu'une version est prête.", id="fr-lorsque"),
    pytest.param("Utilisez ceci dès que le build échoue.", id="fr-des-que"),
    pytest.param("Utilisez ceci chaque fois que le build échoue.", id="fr-chaque-fois-que"),
    pytest.param("Utilisez ceci en cas de panne du build.", id="fr-en-cas-de"),
    pytest.param("Utilisez ceci lors de la publication d'une version.", id="fr-lors-de"),
    pytest.param("Verwende dies sobald ein Release ansteht.", id="de-sobald"),
    pytest.param("Verwende dies immer dann bei jedem Release.", id="de-immer-dann"),
    pytest.param("Gere relatórios sempre que houver uma versão.", id="pt-sempre-que"),
    pytest.param("Gere relatórios cada vez que uma versão sair.", id="pt-cada-vez-que"),
    pytest.param("Gere relatórios em caso de falha no build.", id="pt-em-caso-de"),
    pytest.param("Use ao executar a publicação de uma versão.", id="pt-ao-executar"),
    pytest.param("エラーが発生したときには、このスキルを使います。", id="ja-toki-ni-wa-after-verb"),
    pytest.param("デプロイ時には、このスキルを使います。", id="ja-ji-ni-wa-after-noun"),
    pytest.param("배포 시 사용하는 스킬입니다.", id="ko-noun-si-deploy"),
    pytest.param("커밋 시 실행합니다.", id="ko-noun-si-commit"),
    pytest.param("구매 시 영수증을 발행합니다.", id="ko-noun-si-purchase"),
    pytest.param("판매 시 재고를 갱신합니다.", id="ko-noun-si-sale"),
    pytest.param("需要生成报告时，请使用本技能。", id="zh-shi-comma-qing-shiyong"),
    pytest.param("在用户提交代码时运行检查。", id="zh-shi-yunxing"),
    pytest.param("当条件合适时调用此工具。", id="zh-dang-closing-heshi"),
    pytest.param("当CPU使用率超过警戒水平时触发告警。", id="zh-dang-closing-shuiping"),
    pytest.param("适用于负载超过水平时的告警。", id="zh-shiyong-shuiping"),
    pytest.param("当文件较小时跳过压缩。", id="zh-dang-closing-jiaoxiao"),
    pytest.param("适用于数据量较小时的工具。", id="zh-shiyong-jiaoxiao"),
    pytest.param("適用於負載超過水平時的告警。", id="zh-trad-shiyong-shuiping"),
    pytest.param("当仓库中没有时自动创建目录。", id="zh-dang-closing-meiyou"),
    pytest.param("当新版本来临时自动升级。", id="zh-dang-closing-lailin"),
    pytest.param("배포 스크립트입니다. 필요한 때 사용합니다.", id="ko-piryohan-ttae"),
    pytest.param("いつ使うか：リリース前。", id="ja-itsu-tsukau"),
    pytest.param("当请求超时，自动重试并记录日志。", id="zh-dang-chaoshi"),
    pytest.param("当事件到达时，发送通知。", id="zh-dang-shijian"),
    pytest.param("Beim Erstellen eines Release verwenden.", id="de-beim-verwenden"),
    pytest.param("Verwenden Sie diesen Skill zur Prüfung und Aktualisierung der Dokumentation beim Erstellen eines Release.", id="de-beim-long-gap"),
    pytest.param("Beim Erstellen eines Release verwende diesen Skill.", id="de-beim-first-verwende"),
    pytest.param("Beim Erstellen eines Release: nutze diesen Skill.", id="de-beim-first-nutze"),
    pytest.param("Beim Erstellen eines Release benutze diesen Skill.", id="de-beim-first-benutze"),
    pytest.param("Verwende diesen Skill z. B. beim Erstellen eines Release.", id="de-beim-abbreviation"),
    pytest.param("Beim Deployen mit z. B. GitHub Actions verwende diesen Skill.", id="de-beim-abbreviation-capitalised"),
    pytest.param("Beim Aktualisieren auf Python 3.14 verwende diesen Skill.", id="de-beim-version-number"),
    pytest.param("当事人使用时自动记录。", id="zh-dangshiren-shiyongshi"),
    pytest.param("当事人确认超时后，请使用此技能。", id="zh-dangshiren-chaoshi-hou"),
    pytest.param("当事人需要超时处理，请使用本技能重试。", id="zh-dangshiren-chaoshi-chuli-use"),
    pytest.param("當事人需要超時處理，請使用本技能重試。", id="zh-hant-dangshiren-chaoshi-chuli-use"),
    pytest.param("Erstellt Berichte usw. Nutzen Sie diesen Skill beim Deployen.", id="de-abbreviation-nutzen-sie"),
    pytest.param("Erstellt Berichte usw. Rufen Sie diesen Skill beim Deployen auf.", id="de-abbreviation-rufen-sie-auf"),
    pytest.param("Erstellt Berichte usw. Setzen Sie diesen Skill beim Deployen ein.", id="de-abbreviation-setzen-sie-ein"),
    pytest.param("Nutze diesen Skill beim Deployen.", id="de-nutze-beim"),
    pytest.param("Du nutzt diesen Skill beim Deployen.", id="de-nutzt-beim"),
    pytest.param("Einsatz: Verwende diesen Skill beim Deployen.", id="de-label-verwende-beim"),
    pytest.param("- Nutze diesen Skill beim Deployen.", id="de-bullet-nutze-beim"),
    pytest.param("\u201eRufe diesen Skill beim Deployen auf.", id="de-quote-ruf-beim-auf"),
    pytest.param("Du verwendest diesen Skill beim Deployen.", id="de-verwendest-beim"),
    pytest.param("Du benutzt diesen Skill beim Deployen.", id="de-benutzt-beim"),
    pytest.param("Beim Deployen nutzt du diesen Skill.", id="de-beim-nutzt"),
    pytest.param("いつ商用ではなくこのスキルを使うか。", id="ja-itsu-shiyou-after-noun"),
    pytest.param("Benutze diesen Skill beim Deployen.", id="de-benutze-beim"),
    pytest.param("Sie können diesen Skill beim Deployen nutzen.", id="de-nutzen-beim"),
    pytest.param("Sie können diesen Skill beim Deployen benutzen.", id="de-benutzen-beim"),
    pytest.param("Diesen Skill beim Deployen einsetzen.", id="de-einsetzen-beim"),
    pytest.param("Beim Deployen diesen Skill einsetzen.", id="de-beim-einsetzen"),
    pytest.param("Diesen Skill beim Deployen aufrufen.", id="de-aufrufen-beim"),
    pytest.param("Beim Deployen diesen Skill aufrufen.", id="de-beim-aufrufen"),
    pytest.param("Beim Deployen nutzen Sie diesen Skill.", id="de-beim-nutzen"),
    pytest.param("Beim Deployen benutzen Sie diesen Skill.", id="de-beim-benutzen"),
    pytest.param("Beim Deployen verwenden Sie diesen Skill.", id="de-beim-verwenden-sie"),
    pytest.param("Diesen Skill beim Deployen verwenden.", id="de-beim-verwenden-last"),
    pytest.param("Erstellt Berichte usw. Verwenden diesen Skill beim Deployen.", id="de-abbreviation-verwenden"),
    pytest.param("Rufe diesen Skill beim Deployen auf.", id="de-ruf-beim-auf"),
    pytest.param("Setze diesen Skill beim Deployen ein.", id="de-setz-beim-ein"),
    pytest.param("Beim Deployen rufe diesen Skill auf.", id="de-beim-ruf-auf"),
    pytest.param("Beim Deployen setze diesen Skill ein.", id="de-beim-setz-ein"),
    pytest.param("Rufe diesen Skill auf, z. B. beim Deployen.", id="de-ruf-auf-beim"),
    pytest.param("Setze diesen Skill ein, z. B. beim Deployen.", id="de-setz-ein-beim"),
    pytest.param("请求超时，请使用本技能重试。", id="zh-chaoshi-comma-use"),
    pytest.param("超时，请使用本技能重试。", id="zh-chaoshi-comma-use-bare"),
    pytest.param("延时，请使用此技能。", id="zh-yanshi-comma-use"),
    pytest.param("遇到超时请使用本技能。", id="zh-chaoshi-qing-use"),
    pytest.param("遇到耗时,调用本技能。", id="zh-haoshi-comma-use"),
    pytest.param("超时使用本工具重试。", id="zh-chaoshi-shiyong-no-qing"),
    pytest.param("请求超时触发本技能重试。", id="zh-chaoshi-chufa-no-qing"),
    pytest.param("遇到延时运行本技能。", id="zh-yanshi-yunxing-no-qing"),
    pytest.param("当事人签字时，生成归档报告。", id="zh-dangshiren-shi"),
    pytest.param("いつこのスキルを使うか：リリース前。", id="ja-itsu-object-tsukau"),
    pytest.param("いつ、このスキルを使うか。", id="ja-itsu-comma-tsukau"),
    pytest.param("いつこのスキルを呼び出すか。", id="ja-itsu-yobidasu"),
    pytest.param("いつこのスキルを起動する？", id="ja-itsu-kidou"),
    pytest.param("いつこのスキルを発動する？", id="ja-itsu-hatsudou"),
    pytest.param("いつこのスキルを実行する？", id="ja-itsu-jikkou"),
    pytest.param("いつ参照すべきか", id="ja-itsu-sanshou"),
    pytest.param("いつこのリポジトリのリリース前の設定ファイル検証にこのスキルを使うか。", id="ja-itsu-long-object-tsukau"),
    pytest.param("いつ適用するか", id="ja-itsu-tekiyou"),
    pytest.param("いつこれを利用する？", id="ja-itsu-riyou"),
    pytest.param("いつこのスキルを使おうか？", id="ja-itsu-tsukaou"),
    pytest.param("いつこのスキルを使いますか。", id="ja-itsu-tsukai"),
    pytest.param("いつこのスキルを使用しますか。", id="ja-itsu-shiyou"),
    pytest.param("いつこのスキルが使えますか。", id="ja-itsu-tsukae"),
    pytest.param("いつこのスキルを使わないか。", id="ja-itsu-tsukawa"),
    pytest.param("いつこのスキルを使ったか。", id="ja-itsu-tsukatt"),
    pytest.param("いつこのスキルを用いるか。", id="ja-itsu-mochii"),
    pytest.param("适用于编写 PRD、记录产品需求、准备功能规格，或评审现有 PRD。", id="zh-shiyongyu-activity-list"),
    pytest.param("適用於撰寫 PRD、記錄產品需求，或審閱既有 PRD。", id="zh-hant-shiyongyu-activity-list"),
    pytest.param("适用于以下任务：\n- 编写 PRD\n- 记录产品需求", id="zh-shiyongyu-yixia-colon"),
    pytest.param("适用于如下情形：生成发布说明、审查代码。", id="zh-shiyongyu-ruxia-colon"),
    pytest.param("适用于下列任务：代码审查、安全扫描。", id="zh-shiyongyu-xialie-colon"),
    pytest.param("適用於以下任務：產生發布說明、審查程式碼。", id="zh-hant-shiyongyu-yixia-colon"),
    pytest.param("適用於下列任務：程式碼審查、安全掃描。", id="zh-hant-shiyongyu-xialie-colon"),
    pytest.param("適用於如下情形：產生發布說明。", id="zh-hant-shiyongyu-ruxia-colon"),
    pytest.param("适用于以下条件：用户已登录。", id="zh-shiyongyu-yixia-tiaojian-colon"),
    pytest.param("适用于以下任务:编写 PRD、记录产品需求。", id="zh-shiyongyu-yixia-ascii-colon"),
    pytest.param("当 Agent 执行特定操作（文件修改、代码生成）前后自动触发检查。", id="zh-dang-qianhou-zidong-chufa"),
    pytest.param("当请求到达前后自动调用本技能。", id="zh-dang-qianhou-zidong-diaoyong"),
    pytest.param("當 Agent 執行特定操作前後自動觸發檢查。", id="zh-hant-dang-qianhou-zidong-chufa"),
]

# No "when" clause in the language's own words; also the wording a bare cue would wrongly accept.
NO_WHEN = [
    pytest.param("生成发布说明和变更日志，支持多种格式。", id="zh-plain"),
    pytest.param("使用这个工具可以生成图表和报告。", id="zh-shiyong-alone"),
    pytest.param("用于生成 API 文档的命令行工具。", id="zh-yongyu-alone"),
    pytest.param("当前项目的依赖分析工具。", id="zh-dangqian-not-when"),
    pytest.param("コードを整形するツールです。使用する言語は Python と Go です。", id="ja-plain"),
    pytest.param("実際にデータを変換します。", id="ja-jissai-not-sai"),
    pytest.param("任意のタイミングでの自動圧縮ではなく、手動で行う。", id="ja-taimingu-not-when"),
    pytest.param("ときどきエラーを直す補助ツールです。", id="ja-tokidoki-not-toki"),
    pytest.param("그때그때 빌드 결과를 정리합니다.", id="ko-geuttae-not-ttae"),
    pytest.param("한때 사용되던 API를 최신 버전으로 마이그레이션하는 도구입니다.", id="ko-hanttae-not-ttae"),
    pytest.param("当前项目支持按时间排序的依赖分析工具。", id="zh-dangqian-shijian-not-when"),
    pytest.param("Formats output and falls back to plain text on error.", id="en-falls-not-german-falls"),
    pytest.param("相当于一个代码格式化工具，支持实时预览。", id="zh-xiangdang-shishi-not-when"),
    pytest.param("用户说明生成的报告格式，并输出 JSON。", id="zh-yonghu-shuoming-not-when"),
    pytest.param("ビルドの場合によっては失敗するツールです。", id="ja-baai-niyotte-not-when"),
    pytest.param("いつか使えるように整理したライブラリです。", id="ja-itsuka-not-when"),
    pytest.param("모든 경우에 적용되는 린터입니다.", id="ko-modeun-gyeongu-not-when"),
    pytest.param("보고서를 생성하는 도구입니다. 때로는 오류를 출력합니다.", id="ko-ttaeroneun-not-when"),
    pytest.param("현대 시 작품을 번역합니다.", id="ko-si-poem-not-when"),
    pytest.param("매 시 정각에 백업합니다.", id="ko-si-hour-not-when"),
    pytest.param("国際化対応の文字列を抽出します。", id="ja-kokusai-not-sai"),
    pytest.param("배포를 자동화하는 도구입니다. 파이프라인을 구성합니다.", id="ko-plain"),
    pytest.param("오류가 많기 때문에 도구를 만들었습니다.", id="ko-ttaemun-not-ttae"),
    pytest.param("많은 경우에 유용한 도구입니다.", id="ko-manheun-gyeongu-not-when"),
    pytest.param("该工具用于恰当地处理数据，并在执行时输出日志。", id="zh-qiadang-cross-clause-not-when"),
    pytest.param("适合各种场合的文档生成工具。", id="zh-changhe-not-when"),
    pytest.param("提供实时调用接口的数据服务工具。", id="zh-shishi-diaoyong-not-when"),
    pytest.param("该工具应当在部署时检查配置。", id="zh-yingdang-not-when"),
    pytest.param("用户要求的格式可配置。", id="zh-yonghu-yaoqiu-de-not-when"),
    pytest.param("支持同时使用多个模型的代码生成工具。", id="zh-tongshi-shiyong-not-when"),
    pytest.param("同时调用多个 API 的封装库。", id="zh-tongshi-diaoyong-not-when"),
    pytest.param("定时调用接口的监控工具。", id="zh-dingshi-diaoyong-not-when"),
    pytest.param("支持多种使用场景的格式工具。", id="zh-shiyong-changjing-noun-not-when"),
    pytest.param("当前后端分离的项目使用同一套配置。", id="zh-dangqianhou-duanfenli-not-when"),
    pytest.param("适用于配置管理的工具。", id="zh-shiyongyu-noun-peizhi-not-when"),
    pytest.param("适用于以下平台的工具。", id="zh-shiyongyu-yixia-no-colon-not-when"),
    pytest.param("適用於以下平台的工具。", id="zh-hant-shiyongyu-yixia-no-colon-not-when"),
    pytest.param("适用于以下平台的工具：Linux、macOS。", id="zh-shiyongyu-yixia-scope-colon-not-when"),
    pytest.param("適用於以下平台的工具：Linux、macOS。", id="zh-hant-shiyongyu-yixia-scope-colon-not-when"),
    pytest.param("适用于以下平台的开发工作：Linux、macOS。", id="zh-shiyongyu-yixia-scope-de-gongzuo-not-when"),
    pytest.param("适用于以下 Linux 发行版的安装步骤：Ubuntu、Fedora。", id="zh-shiyongyu-yixia-scope-de-buzhou-not-when"),
    pytest.param("適用於以下資料庫的操作：MySQL、PostgreSQL。", id="zh-hant-shiyongyu-yixia-scope-de-caozuo-not-when"),
    pytest.param("适用于以下平台。本工具支持：JSON 与 YAML。", id="zh-shiyongyu-yixia-colon-next-sentence-not-when"),
    pytest.param("适用于以下平台的工具，支持：JSON 与 YAML。", id="zh-shiyongyu-yixia-comma-feature-colon-not-when"),
    pytest.param("适用于部署平台的工具。", id="zh-shiyongyu-noun-bushu-not-when"),
    pytest.param("適用於調試器的工具。", id="zh-hant-shiyongyu-noun-tiaoshi-not-when"),
    pytest.param("适用于配置管理的工具，支持 JSON、YAML 格式。", id="zh-activity-list-separate-clause"),
    pytest.param("適用於配置管理的工具，支援 JSON、YAML 格式。", id="zh-hant-activity-list-separate-clause"),
    pytest.param("适用于部署平台的工具,支持 JSON、YAML。", id="zh-activity-list-ascii-comma"),
    pytest.param("整理当事人签约前后执行合同的记录。", id="zh-dangshiren-qianhou-records"),
    pytest.param("整理當事人簽約前後執行合同的紀錄。", id="zh-hant-dangshiren-qianhou-records"),
    pytest.param("相当于前后调用的工具。", id="zh-xiangdang-qianhou-not-when"),
    pytest.param("요청 시스템을 구축합니다.", id="ko-yeongcheong-siseutem-not-when"),
    pytest.param("ブラウザで起動するビューアです。", id="ja-browser-kidou-not-when"),
    pytest.param("该工具在当天的备份后执行清理。", id="zh-dangtian-not-when"),
    pytest.param("用户说的格式可配置。", id="zh-yonghu-shuo-de-not-when"),
    pytest.param("解析用户请求数据并输出 JSON。", id="zh-yonghu-qingqiu-noun-not-when"),
    pytest.param("该工具用于临时使用的文档生成。", id="zh-linshi-shiyong-not-when"),
    pytest.param("有时调用此工具生成报告。", id="zh-youshi-diaoyong-not-when"),
    pytest.param("トリガーを設定して通知するツールです。", id="ja-torigaa-noun-not-when"),
    pytest.param("当今时代的数据分析工具。", id="zh-dangjin-not-when"),
    pytest.param("分析当季数据，同时生成报告。", id="zh-dangji-tongshi-not-when"),
    pytest.param("统计当月销售额，同时输出图表。", id="zh-dangyue-tongshi-not-when"),
    pytest.param("分析当季数据同时生成报告。", id="zh-dangji-tongshi-no-comma-not-when"),
    pytest.param("ファイルを瞬時に変換するスキル。", id="ja-shunji-ni-not-when"),
    pytest.param("データを即時に集計します。", id="ja-sokuji-ni-not-when"),
    pytest.param("ログを定時に整理します。", id="ja-teiji-ni-not-when"),
    pytest.param("常時に監視します。", id="ja-jouji-ni-not-when"),
    pytest.param("보고서를 만듭니다. 때때로 사용하세요.", id="ko-ttaettaero-not-when"),
    pytest.param("Génère des notes de version quand même.", id="fr-quand-meme-not-when"),
    pytest.param("用户提到的文件路径会被解析。", id="zh-yonghu-tidao-noun-not-when"),
    pytest.param("适用于 Python 项目的格式化工具。", id="zh-shiyong-yu-scope-not-when"),
    pytest.param("いつの間にか動く。", id="ja-itsunoma-not-when"),
    pytest.param("适用于所有时间段的工具。", id="zh-shiyong-yu-shijianduan-not-when"),
    pytest.param("用于处理用户请求时间序列数据的工具。", id="zh-yonghu-qingqiu-shijian-not-when"),
    pytest.param("任何时候都可以用这个工具。", id="zh-renhe-shihou-not-when"),
    pytest.param("适时使用本工具整理笔记。", id="zh-shi-shiyong-not-when"),
    pytest.param("ほとんどの場合、このツールは正常に動作します。", id="ja-hotondo-no-baai-not-when"),
    pytest.param("当作文档生成工具，支持按时输出。", id="zh-dangzuo-not-when"),
    pytest.param("様々なシーンで使える整形ツールです。", id="ja-scene-usable-not-when"),
    pytest.param("Genera informes de publicación a partir de registros.", id="es-plain"),
    pytest.param("Génère des notes de version à partir de l'historique.", id="fr-plain"),
    pytest.param("Erzeugt Release-Notizen aus dem Git-Verlauf.", id="de-plain"),
    pytest.param("Gera notas de versão a partir do histórico.", id="pt-plain"),
    pytest.param("Создаёт отчёты о релизах из логов.", id="ru-plain"),
    pytest.param("Выпускает сборки, которые когда-нибудь понадобятся.", id="ru-kogda-nibud-not-when"),
    pytest.param("いつまでも使えるツールです。", id="ja-itsumade-not-when"),
    pytest.param("交際相手の情報を整理するツールです。", id="ja-kousai-not-sai"),
    pytest.param("時には失敗するが、通常は動作します。", id="ja-tokini-wa-not-when"),
    pytest.param("ある時は動かないツールです。", id="ja-aru-toki-wa-not-when"),
    pytest.param("一時は失敗したが、今は動きます。", id="ja-ichiji-wa-not-when"),
    pytest.param("平時は通常通りに動作するツールです。", id="ja-heiji-wa-not-when"),
    pytest.param("一時に複数のファイルを処理します。", id="ja-ichiji-ni-not-when"),
    pytest.param("平時に動くが、負荷は小さいツールです。", id="ja-heiji-ni-not-when"),
    pytest.param("Genera informes de vez en cuando.", id="es-vez-en-cuando-not-when"),
    pytest.param("Gera relatórios de vez em quando.", id="pt-vez-em-quando-not-when"),
    pytest.param("充当代码格式化工具，并在执行时输出日志。", id="zh-chongdang-shi-not-when"),
    pytest.param("条件式の場合分けを整理するツールです。", id="ja-baai-wake-not-when"),
    pytest.param("ひときわ読みやすいドキュメントを作成するツールです。", id="ja-hitokiwa-not-when"),
    pytest.param("PostgreSQL 트리거를 생성하고 관리하는 도구입니다.", id="ko-tritgeo-noun-not-when"),
    pytest.param("每天准时运行备份任务。", id="zh-zhunshi-not-when"),
    pytest.param("在项目当中定时清理缓存。", id="zh-dang-zhong-dingshi-not-when"),
    pytest.param("このツールは時には失敗します。", id="ja-toki-ni-wa-adverb-after-wa"),
    pytest.param("彼はときには休む。", id="ja-toki-ni-wa-adverb-after-ha"),
    pytest.param("当用户提交代码后定时清理缓存。", id="zh-dang-closing-dingshi-not-when"),
    pytest.param("彼もときには休む。", id="ja-toki-ni-wa-adverb-after-mo"),
    pytest.param("彼がときには休む。", id="ja-toki-ni-wa-adverb-after-ga"),
    pytest.param("이때 로그를 정리하는 도구입니다.", id="ko-ittae-this-time-not-when"),
    pytest.param("서울 시 공공데이터를 수집하는 도구입니다.", id="ko-seoul-si-place-not-when"),
    pytest.param("适用于实时数据处理的工具。", id="zh-shi-shi-realtime-not-when"),
    pytest.param("適用於實時數據處理的工具。", id="zh-trad-shi-shi-realtime-not-when"),
    pytest.param("場合の数を数えるツールです。", id="ja-baai-no-kazu-not-when"),
    pytest.param("用户请求日志并生成报表的工具。", id="zh-qingqiu-rizhi-not-when"),
    pytest.param("当用户提交代码后准时清理缓存。", id="zh-zhunshi-closing-not-when"),
    pytest.param("每小时运行备份。", id="zh-xiaoshi-closing-not-when"),
    pytest.param("이 때 로그를 정리하는 도구입니다.", id="ko-i-ttae-not-when"),
    pytest.param("当用户提交代码后即时清理缓存。", id="zh-dang-closing-jishi-not-when"),
    pytest.param("当用户提交代码后小时清理缓存。", id="zh-dang-closing-xiaoshi-hour-not-when"),
    pytest.param("當用戶提交代碼後準時清理緩存。", id="zh-trad-dang-closing-zhunshi-not-when"),
    pytest.param("用戶請求日誌並生成報表的工具。", id="zh-trad-yonghu-qingqiu-rizhi-not-when"),
    pytest.param("解析用户请求头并输出结果。", id="zh-yonghu-qingqiu-tou-not-when"),
    pytest.param("统计用户请求量的工具。", id="zh-yonghu-qingqiu-liang-not-when"),
    pytest.param("适用于即时通讯的工具。", id="zh-shi-jishi-not-when"),
    pytest.param("適用於即時通訊的工具。", id="zh-trad-shi-jishi-not-when"),
    pytest.param("适用于定时任务的调度工具。", id="zh-shi-dingshi-not-when"),
    pytest.param("适用于时序数据分析的工具。", id="zh-shi-shixu-not-when"),
    pytest.param("适用于时代背景的分析工具。", id="zh-shi-daibei-not-when"),
    pytest.param("アイデアを思いつくためのブレインストーミング支援ツール。", id="ja-omoitsuku-not-itsu"),
    pytest.param("最新の仕様に追いつくためのドキュメント要約ツール。", id="ja-oitsuku-not-itsu"),
    pytest.param("ユーザーが食いつくキャッチコピーを生成する。", id="ja-kuitsuku-not-itsu"),
    pytest.param("こいつはPDFを結合するツール。", id="ja-koitsu-not-itsu"),
    pytest.param("分析耗时调用链路并生成报告。", id="zh-haoshi-not-when"),
    pytest.param("监控超时调用并发出告警。", id="zh-chaoshi-not-when"),
    pytest.param("统计超时执行的任务。", id="zh-chaoshi-zhixing-not-when"),
    pytest.param("Hilft beim Verwenden von Git.", id="de-hilft-beim-verwenden-not-when"),
    pytest.param("Hilft beim Nutzen von Git-Hooks.", id="de-hilft-beim-nutzen-not-when"),
    pytest.param("Unterstützt beim Aufrufen von APIs.", id="de-unterstuetzt-beim-aufrufen-not-when"),
    pytest.param("整理当事人信息，统计接口超时。", id="zh-dangshiren-chaoshi-period-not-when"),
    pytest.param("整理当事人信息，统计超时处理次数。", id="zh-dangshiren-chaoshi-chuli-not-when"),
    pytest.param("支持超时处理，调用接口生成报告。", id="zh-chaoshi-chuli-bare-verb-not-when"),
    pytest.param("Erstellt Berichte usw. Der Nutzen Sie ist groß und hilft beim Schreiben.", id="de-abbreviation-noun-sie-not-when"),
    pytest.param("Hilft beim Schreiben von Texten und achtet auf den guten Ruf des Unternehmens.", id="de-ruf-noun-not-use"),
    pytest.param("Hilft beim Schreiben und stärkt den Nutzen für Teams.", id="de-nutzen-noun-not-use"),
    pytest.param("いつ発売されるかを予測する商用ツール。", id="ja-itsu-shouyou-not-use"),
    pytest.param("支持延时执行的任务队列管理工具。", id="zh-yanshi-not-when"),
    pytest.param("整理当事人信息，统计查询耗时。", id="zh-dangshiren-not-when"),
    pytest.param("Hilft beim Schreiben von Commit-Nachrichten.", id="de-hilft-beim-not-when"),
    pytest.param("Unterstützt Sie beim Erstellen von Berichten.", id="de-unterstuetzt-beim-not-when"),
    pytest.param("Nutze das Tool. Hilft beim Schreiben.", id="de-sentence-boundary"),
    pytest.param("Nutze das Tool. KI hilft beim Schreiben.", id="de-sentence-boundary-acronym"),
    pytest.param("Nutze das Tool. „Hilft beim Schreiben“ beschreibt seine Funktion.", id="de-sentence-boundary-quote"),
    pytest.param("整理当事人信息，统计查询超时记录。", id="zh-dangshiren-chaoshi-jilu-not-when"),
    pytest.param("整理当事人信息，统计查询耗时和超时次数。", id="zh-dangshiren-two-durations-not-when"),
    pytest.param("整理当事人信息，统计查询用时。", id="zh-dangshiren-yongshi-not-when"),
    pytest.param("そいつを使って生成したログを解析するツール。", id="ja-soitsu-not-itsu"),
    pytest.param("あいつを使うツール。", id="ja-aitsu-not-itsu"),
    pytest.param("どいつを使うか判定するツール。", id="ja-doitsu-not-itsu"),
    pytest.param("適用於延時的工具。", id="zh-hant-shiyongyu-yanshi-not-when"),
    pytest.param("适用于监控超时的工具。", id="zh-shiyongyu-chaoshi-not-when"),
    pytest.param("适用于统计耗时的工具。", id="zh-shiyongyu-haoshi-not-when"),
    pytest.param("適用於統計耗時的工具。", id="zh-hant-shiyongyu-haoshi-not-when"),
    pytest.param("適用於監控超時的工具。", id="zh-hant-shiyongyu-chaoshi-not-when"),
    pytest.param("适用于延时的工具。", id="zh-shiyongyu-yanshi-not-when"),
    pytest.param("整理当事人信息，统计查询耗時。", id="zh-hant-dangshiren-haoshi-not-when"),
    pytest.param("ついつい使いたくなるアイデアを思いつくツール。", id="ja-omoitsuku-tsukau-not-itsu"),
    pytest.param("こいつを使うツール。", id="ja-koitsu-tsukau-not-itsu"),
    pytest.param("いつも使えるPDF結合ツール。", id="ja-itsumo-tsukae-not-itsu"),
    pytest.param("アイデアを思いつく使い方を提案する。", id="ja-omoitsuku-tsukai-not-itsu"),
]


@pytest.mark.parametrize("description", HAS_WHEN)
def test_a_native_when_cue_is_accepted(description):
    assert when_clause_found(description) is True


@pytest.mark.parametrize("description", NO_WHEN)
def test_a_description_without_a_when_cue_is_flagged(description):
    assert when_clause_found(description) is False


@pytest.mark.parametrize(
    "description",
    [
        pytest.param("يساعد في كتابة ملاحظات الإصدار من السجل.", id="arabic"),
        pytest.param("ช่วยเขียนบันทึกการเผยแพร่จากประวัติ", id="thai"),
        pytest.param("מסייע בכתיבת הערות שחרור מתוך היסטוריית הקוד.", id="hebrew"),
    ],
)
def test_a_script_no_cue_list_covers_is_not_checked(description):
    assert when_clause_found(description) is None


def test_a_long_german_description_without_a_terminator_is_read_in_linear_time(monkeypatch):
    searched = count_pattern(monkeypatch, when_cues, "_DE_BEIM_RE")
    checked = count_calls(monkeypatch, when_cues, "_de_verb_in", size=lambda pattern, sentence: len(sentence))
    for unit in ("rufe beim ", "beim nutze ", "Hilft beim Bauen "):

        def run(k: int, unit: str = unit) -> object:
            return when_clause_found(unit * k)

        for tally in (searched, checked):
            assert work_ratio(tally, run, 100) < WORK_LIMIT


def test_repeated_itsu_without_a_use_verb_is_read_in_linear_time():
    ratio, result = growth(lambda k: (lambda: when_clause_found("いつ " * k)), 200)
    assert result is False
    assert ratio < GROWTH_LIMIT


def test_an_itsu_cue_has_no_distance_limit_inside_its_sentence():
    assert when_clause_found("いつ" + "あ" * 81 + "使うか。") is True
    assert when_clause_found("いつ" + "あ" * 5000 + "使う") is True
    assert when_clause_found("いつ" + "あ" * 100 + "。使う") is False


def test_the_changelog_states_no_distance_limit_for_the_itsu_cue():
    # The entry is a fragment until a release collects it into CHANGELOG.md: read it wherever it is.
    project = Path(__file__).resolve().parent.parent
    lead = "**`description-no-when` no longer takes a capability word"
    texts = [p.read_text(encoding="utf-8") for p in (project / "changelog.d").glob("*.md")]
    texts.append((project / "CHANGELOG.md").read_text(encoding="utf-8"))
    entries = [text[text.index(lead):].split("\n- ", 1)[0] for text in texts if lead in text]
    assert len(entries) == 1
    assert "80 characters" not in entries[0] and "at any distance" in entries[0]


class _CountedSentence(str):
    """A sentence that adds the length of everything read from it, by slice or by index, to ``tally``."""

    tally = Tally()

    def __getitem__(self, key):
        part = super().__getitem__(key)
        self.tally.size += len(part)
        return part


def test_a_capitalised_noun_after_beim_is_checked_without_copying_the_text_before_it():
    # each rejected `Ruf` once copied the text before it: quadratic, 200000 of them took seconds
    pattern = when_cues._DE_USE_PARTICLE_RES[0][0]

    def run(k):
        return when_cues._de_verb_in(pattern, _CountedSentence("Hilft beim Schreiben " + "Ruf " * k))

    assert work_ratio(_CountedSentence.tally, run, 500) < WORK_LIMIT


@pytest.mark.parametrize("abbreviation", ["Nr", "Abs", "Art", "Kap", "Tel", "Bd", "Hrsg", "zzgl", "exkl", "Mio", "Mrd"])
def test_a_german_abbreviation_does_not_end_the_sentence_with_beim(abbreviation):
    assert when_clause_found(f"Verwende diesen Skill laut {abbreviation}. 3 beim Deployen.") is True
    assert when_clause_found(f"Hilft beim Schreiben. Verwende diesen Skill laut {abbreviation}. 3.") is False


@pytest.mark.parametrize("abbreviation", ["usw", "etc", "bzw", "Art", "Nr"])
def test_a_capitalised_use_verb_after_an_abbreviation_starts_a_sentence(abbreviation):
    assert when_clause_found(f"Erstellt Berichte, Tabellen {abbreviation}. Verwende diesen Skill beim Deployen.") is True
    assert when_clause_found(f"Erstellt Berichte {abbreviation}. Verwende diesen Skill. Hilft beim Schreiben.") is False


def test_an_abbreviation_before_a_noun_that_starts_like_a_use_verb_does_not_end_the_sentence():
    assert when_clause_found("Verwende diesen Skill, um z. B. Nutzdaten beim Testen zu prüfen.") is True


@pytest.mark.parametrize("noun", ["Ruf und Ansehen", "Nutzen und Risiken", "Setz und Ruf"])
def test_a_capitalised_noun_that_can_be_a_verb_after_an_abbreviation_does_not_end_the_sentence(noun):
    assert when_clause_found(f"Verwende diesen Skill, um z. B. {noun} beim Kunden zu verbessern.") is True


def test_an_english_when_clause_still_passes_in_a_cjk_description():
    assert when_clause_found("发布说明生成器。Use when a release is cut.") is True


def test_a_cjk_skill_without_a_cue_gets_the_warning_end_to_end(tmp_path):
    skill_dir = tmp_path / "skills" / "release"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: release\ndescription: 生成发布说明和变更日志，支持多种格式。\n---\n# Body\n",
        encoding="utf-8",
    )
    [review] = review_skills(read_skill_manifest(tmp_path))
    assert review is not None
    assert [f.code for f in review.findings] == ["description-no-when"]


def test_a_cjk_skill_with_a_native_cue_gets_no_warning_end_to_end(tmp_path):
    skill_dir = tmp_path / "skills" / "release"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: release\ndescription: 生成发布说明。当用户要求写发布说明时使用。\n---\n# Body\n",
        encoding="utf-8",
    )
    [review] = review_skills(read_skill_manifest(tmp_path))
    assert review is not None
    assert "description-no-when" not in [f.code for f in review.findings]


@pytest.mark.parametrize(
    "description",
    [
        pytest.param("يساعد في كتابة ملاحظات الإصدار من السجل.", id="arabic"),
        pytest.param("ช่วยเขียนบันทึกการเผยแพร่จากประวัติ", id="thai"),
        pytest.param("מסייע בכתיבת הערות שחרור מתוך היסטוריית הקוד.", id="hebrew"),
    ],
)
def test_a_script_no_cue_list_covers_gets_no_warning_end_to_end(tmp_path, description):
    skill_dir = tmp_path / "skills" / "release"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: release\ndescription: {description}\n---\n# Body\n",
        encoding="utf-8",
    )
    [review] = review_skills(read_skill_manifest(tmp_path))
    assert review is not None
    assert "description-no-when" not in [f.code for f in review.findings]


@pytest.mark.parametrize(
    "description",
    [
        pytest.param("يساعد في كتابة ملاحظات الإصدار من السجل.", id="arabic"),
        pytest.param("ช่วยเขียนบันทึกการเผยแพร่จากประวัติ", id="thai"),
        pytest.param("מסייע בכתיבת הערות שחרור מתוך היסטוריית הקוד.", id="hebrew"),
    ],
)
def test_a_script_no_cue_list_covers_is_reported_as_not_checked(tmp_path, description):
    # "not checked" must not read as a pass: the review says so with a note, and no warning.
    skill_dir = tmp_path / "skills" / "release"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: release\ndescription: {description}\n---\n# Body\n",
        encoding="utf-8",
    )
    [review] = review_skills(read_skill_manifest(tmp_path))
    assert review is not None
    assert [(f.level, f.code) for f in review.findings] == [("note", "description-when-not-checked")]


def test_a_cue_found_description_gets_no_not_checked_note(tmp_path):
    skill_dir = tmp_path / "skills" / "release"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: release\ndescription: 生成发布说明。当用户要求写发布说明时使用。\n---\n# Body\n",
        encoding="utf-8",
    )
    [review] = review_skills(read_skill_manifest(tmp_path))
    assert review is not None
    assert "description-when-not-checked" not in [f.code for f in review.findings]


def test_an_english_when_clause_passes_in_a_script_no_cue_list_covers():
    assert when_clause_found("Δημιουργεί αναφορές. Use when a release is cut.") is True


def test_a_lint_note_row_still_reads_ok(capsys):
    # A lint note on a checked skill is no "not checked" note: the row still says ok.
    from dokimi.commands.catalog_scan import print_skill_row

    row = {
        "name": "release", "manifest_status": None, "path": "skills/release/SKILL.md", "state": "ok",
        "error": None, "disable_model_invocation": False, "nested_in": None,
        "findings": [{"level": "note", "code": "script-lint", "message": "bundled-script lint: shellcheck 1"}],
    }
    print_skill_row(row)
    assert capsys.readouterr().out.splitlines()[0].split("\t")[-1] == "ok"


def test_a_note_only_row_does_not_read_ok(capsys):
    # A skill the check did not read (a note, not a pass) must not print the state "ok".
    from dokimi.commands.catalog_scan import print_skill_row

    row = {
        "name": "release", "manifest_status": None, "path": "skills/release/SKILL.md", "state": "ok",
        "error": None, "disable_model_invocation": False, "nested_in": None,
        "findings": [{"level": "note", "code": "description-when-not-checked", "message": "not checked"}],
    }
    print_skill_row(row)
    first = capsys.readouterr().out.splitlines()[0]
    assert first.split("\t")[-1] == "note: not checked"


@pytest.mark.parametrize("per_skill", [False, True], ids=["catalog", "per-skill"])
def test_the_counts_line_does_not_read_a_not_checked_skill_as_a_plain_ok(tmp_path, capsys, per_skill):
    # The row says "note:", so the header must not count the same skill as a plain pass either.
    from dokimi.cli import build_parser

    skill_dir = tmp_path / "skills" / "release"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: release\ndescription: ช่วยเขียนบันทึกการเผยแพร่จากประวัติ\n---\n# Body\n", encoding="utf-8",
    )
    argv = ["catalog", "check", "--root", str(tmp_path), "--kind", "skills"] + (["--per-skill"] if per_skill else [])
    args = build_parser().parse_args(argv)
    args.func(args)
    header = capsys.readouterr().out.splitlines()[0]
    assert "; 1 ok (1 not checked), 0 warn, 0 error" in header


@pytest.mark.parametrize(
    "description",
    [
        pytest.param(
            "Use to launch /v1/chat/completions or /v1/completions, troubleshoot a launch, or check model support.",
            id="use-to-launch",
        ),
        pytest.param("Use to find the dominant op under real concurrent traffic.", id="use-to-find"),
        pytest.param("Formats SQL. Use to **format SQL queries**.", id="use-to-markdown"),
        pytest.param("Formats SQL. Use this skill to `format` queries.", id="use-this-skill-to-backtick"),
        pytest.param("Use after model-can-it-fit to validate predicted memory.", id="after-name-then-purpose"),
        pytest.param("Use before a release is cut.", id="before-plain-words"),
        pytest.param("Use it after pre-commit hooks run.", id="after-hyphen-then-more"),
        pytest.param("Run deployment readiness checks. Use before go-live.", id="before-go-live"),
        pytest.param("Run post-merge checks. Use after code-freeze.", id="after-one-hyphen-event"),
        pytest.param("Runs annual reconciliation. Use before end-of-year.", id="before-end-of-year"),
        pytest.param("Runs annual reconciliation. Use after start-of-quarter.", id="after-start-of-quarter"),
        pytest.param("Runs hooks. Use after pre-commit-hooks.sh succeeds.", id="after-filename-dot"),
        pytest.param("Formats SQL. Use when needed to tidy a migration file.", id="needed-then-purpose"),
        pytest.param("Formats SQL. Use when needed, e.g. before a review.", id="needed-comma"),
        pytest.param("Formats SQL. Use when the user asks for formatting, or when needed.", id="needed-after-real-clause"),
        pytest.param("Formats SQL. Use this skill when needed to tidy a migration file.", id="use-this-skill-needed-purpose"),
    ],
)
def test_969_a_use_phrase_that_names_a_situation_is_accepted(description):
    """#969: ``use to``, ``use after <more than a name>`` and a filler beside a real clause count as a when clause."""
    assert when_clause_found(description) is True


@pytest.mark.parametrize(
    "description",
    [
        pytest.param("Benchmarks a server. Use after sglang-xpu-run. Not for vLLM servers.", id="after-name-period"),
        pytest.param("Benchmarks a server. Use before sglang-xpu-run", id="before-name-end"),
        pytest.param("Benchmarks a server. Use after `sglang-xpu-run`; not for vLLM.", id="after-code-name"),
        pytest.param("Formats SQL. Use to.", id="use-to-nothing"),
        pytest.param("Formats SQL. Use it to", id="use-it-to-nothing-end"),
        pytest.param("Formats SQL queries. Use before.", id="before-nothing"),
        pytest.param("Formats SQL queries. Use after.", id="after-nothing"),
        pytest.param("Formats SQL queries. Use it before", id="before-nothing-end"),
        pytest.param("Formats SQL queries and normalises keyword casing. Use when needed.", id="when-needed"),
        pytest.param("Formats SQL. Use if it is necessary!", id="if-it-is-necessary"),
        pytest.param("Formats SQL. Use whenever it\u2019s appropriate", id="whenever-curly-its-appropriate-end"),
        pytest.param("Formats SQL. (Use when relevant)", id="when-relevant-paren"),
        pytest.param("Formats SQL queries. Use when needed.   Use if useful?", id="two-fillers"),
        pytest.param("Formats SQL. Use this skill when needed.", id="use-this-skill-when-needed"),
        pytest.param("Formats SQL. Use to **.", id="use-to-markup-only"),
        pytest.param("Formats SQL. Use to `` .", id="use-to-backticks-only"),
        pytest.param("Formats SQL. Use to __.", id="use-to-underscores-only"),
        pytest.param("Formats SQL. Use when **needed**.", id="when-needed-bold"),
        pytest.param("Formats SQL. Use when `needed`.", id="when-needed-backtick"),
        pytest.param("Formats SQL. Use if it is _necessary_!", id="if-necessary-italic"),
        pytest.param("Formats SQL. Use it whenever appropriate", id="use-it-whenever-appropriate"),
    ],
)
def test_969_a_use_phrase_that_names_no_situation_is_flagged(description):
    """#969: ``use after <skill name>`` and ``use when needed`` state no situation, so ``description-no-when`` fires."""
    assert when_clause_found(description) is False


def test_969_an_empty_description_is_flagged():
    """#969: the filler strip keeps the empty description a plain False."""
    assert when_clause_found("") is False


def test_969_a_filler_does_not_change_the_script_coverage_count():
    """#969: letters of ``Use when needed.`` still count as Latin, so a mostly Latin description is flagged, not skipped."""
    assert when_clause_found("Αναφορές. Use when needed.") is False


@pytest.mark.parametrize("description", [
    'Installs Quark. Applies to "install Quark", "set up Quark", "pip install amd-quark".',
    "Quantizes LLMs. Applies to Llama, Qwen, and similar requests involving FP8.",
    "Quantizes LLMs. APPLIES TO Llama requests.",
])
def test_applies_to_is_a_when_cue(description):
    """#1330: ``Applies to`` followed by the requests that route to the skill is a "when" clause."""
    assert when_clause_found(description) is True


def test_applies_to_inside_a_word_is_not_a_cue():
    """#1330: the cue is the phrase, not a substring of ``reapplies to``."""
    assert when_clause_found("Formats code. It reapplies to every file.") is False


@pytest.mark.parametrize("description", [
    "Formats code. The MIT license applies to this skill.",
    "Formats code. It applies to every file.",
])
def test_applies_to_in_the_middle_of_a_sentence_is_not_a_cue(description):
    """#1330: only a sentence that starts with ``Applies to`` lists the requests that route to the skill."""
    assert when_clause_found(description) is False


@pytest.mark.parametrize("description", [
    "Formats code. **Applies to** Python formatting requests.",
    "**Applies to** Python formatting requests.",
    "Formats code. ~~Applies to~~ Python formatting requests.",
])
def test_applies_to_in_emphasis_at_a_sentence_start_is_a_cue(description):
    """#1330: ``**Applies to**`` starts the sentence as ``Applies to`` does."""
    assert when_clause_found(description) is True



@pytest.mark.parametrize("description", [
    "Ideal for React apps and custom layouts.", "Use as the top-level router for rendering tasks.",
    "Select a backend when 'Hydrogen' is mentioned.",
    "It runs only on `/review` or an explicit ask.",
])
def test_explicit_audience_or_quoted_condition_is_a_when_cue(description):
    assert when_clause_found(description) is True


def test_an_unrelated_ideal_for_in_prose_is_not_a_cue():
    assert when_clause_found("Reads build logs. The output is ideal for printing.") is False
