"""确定性判定单元测试（不依赖网络）。"""

from src.kb_core.playground_judge import judge


def test_number_match_full_coverage():
    passed, how = judge("8个平面，2+2保护", "UB协议采用8个平面，2+2保护配置。")
    assert passed and "number_match" in how


def test_number_match_partial_fails():
    passed, how = judge("16 NPU，8×Ascend", "每台16个NPU。")
    assert not passed


def test_key_match_threshold():
    # 5 个数字命中 4 个 → key_match 半通过
    passed, how = judge("1 2 3 4 5", "答案包含 1 2 3 4 和最终值。")
    assert passed and "key_match" in how


def test_no_number_ref():
    passed, how = judge("采用超平面承载", "由超平面UB总线承载。")
    assert passed and how == "no-number"
