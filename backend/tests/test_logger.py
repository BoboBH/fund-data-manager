from funddm.utils.logger import get_logger

def test_single_handler_per_file(tmp_path):
    l1 = get_logger("t1", str(tmp_path))
    l2 = get_logger("t2", str(tmp_path))
    assert l1.handlers[0] is l2.handlers[0]  # 同一文件共享同一 handler
    l1.info("hello")
    assert (tmp_path / "funddm.log").exists()
