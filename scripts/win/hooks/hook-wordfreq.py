"""Bundle the unmodified English data only; CJK tokenizers are not used."""
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

datas = collect_data_files("wordfreq", includes=[
    "data/large_en.msgpack.gz", "data/small_en.msgpack.gz",
]) + copy_metadata("wordfreq")
excludedimports = ["wordfreq.chinese", "wordfreq.mecab", "jieba", "MeCab"]
