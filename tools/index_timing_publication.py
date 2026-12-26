"""仅为当前正式机器人快照构建可选的逐股查询索引。"""
import logging

from evoquant.services.timing_publication import build_publication_index


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    logging.getLogger(__name__).info('已索引 %d 只发布股票', build_publication_index())
