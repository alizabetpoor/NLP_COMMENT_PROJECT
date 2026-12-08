"""Console/file handlers shared by crawler components."""
import logging
import crawler_config as defaults


def configure_logging(cfg=defaults):
    logger = logging.getLogger("digimoviez")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)
    cfg.LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(cfg.LOG_FORMAT)
    console = logging.StreamHandler()
    console.setLevel(cfg.CONSOLE_LOG_LEVEL)
    file = logging.FileHandler(cfg.LOG_FILE, encoding="utf-8")
    file.setLevel(cfg.FILE_LOG_LEVEL)
    for handler in (console, file):
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    return logger
