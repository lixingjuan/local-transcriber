# 桌面词典精选样本

两本 CSV 使用 word、phonetic、definition、translation 列。英汉词条摘自 [ECDICT](https://github.com/skywind3000/ECDICT/blob/master/ecdict.csv)，随附 MIT 许可。英英词条从 Kaikki 的英语 JSONL 中各取首个词条的一条释义和一个音标，原文由英语 Wiktionary 贡献者编写，按 [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) 提供。原词条与贡献历史可从 [air](https://en.wiktionary.org/wiki/air#English)、[blaze](https://en.wiktionary.org/wiki/blaze#English)、[ember](https://en.wiktionary.org/wiki/ember#English)、[flame](https://en.wiktionary.org/wiki/flame#English) 查看。

## 本批离线真人录音

分母为两个样本词库的并集，共 6 个不同单词。已收录英音 1/6、美音 1/6，任一口音 2/6。airborne、airway、ember、flame 尚未配置录音。统计仅反映当前收录情况。

|词|口音|原始录音（未修改）|作者|许可|
|---|---|---|---|---|
|air|英音|[Commons](https://commons.wikimedia.org/wiki/File:En-uk-air.ogg)|Judith Franck，Association Shtooka|[CC BY 3.0 US](https://creativecommons.org/licenses/by/3.0/us/)|
|blaze|美音|[Commons](https://commons.wikimedia.org/wiki/File:En-us-blaze.ogg)|Neskaya|[CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/)|

## 本地发音包

在 [Yojik 镜像](https://www.yojik.eu/audiocollections/audiocollections.html) 的下载表中选择 `eng-balm-judith`（英音）和可选的 `eng-wcp-us`（美音），点击对应行的 Flac。解压后把原文件放在各自的目录下，保留音频标签和包内许可文件。

```text
vocabulary_data/local/pronunciation/eng-balm-judith/
vocabulary_data/local/pronunciation/eng-wcp-us/
```

音频可以位于这些目录的子目录。放好后重启桌面应用。发音按钮有对应真人录音时优先播放该录音。音标由词典数据提供。

## Wiktionary 录音和音标

下载 [英语录音包](https://huggingface.co/datasets/Reza2kn/wiktionary-ipa-audio-en)，保留 `audio/` 和 `metadata.jsonl`。在项目目录运行下列命令生成本地索引，录音由应用从下载目录直接播放。移动录音包后用新路径重新导入。

```sh
python -m vocabulary_store "$HOME/Downloads/wiktionary-ipa-audio-en"
```
