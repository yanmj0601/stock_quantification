"""单股完整模型的协议版本登记。退出和组合有新成交规则，不适用此登记。

从 6ebb1f3 拆分后的单股指纹已剔除组合、额外退出和离线汇总，保留已验证的
成交、成本和评分。只有登记的执行源码及 V2 门槛组合继续返回原版本号，
其余组合一律按新指纹处理。不得从本地课题或用户请求动态添加对应关系。
"""

_MODEL_VERSIONS = {
    # 原单股完整模型
    'b0c8e5ef35d7f14a46e574d66b4f941be86d63a6a8a9f80ace1b074d7cad4e3b':
        'c764be5474fde7967aa90b1d57bd164d13cb408f44901b209941e15d167fae9f',
    # V2，回撤上限 30%，最低改善 0.002
    'cec464d95ae9b3076d1affaacad4937edf3631a541d0173724022b21f3130711':
        'ebfb69ac9d3a87b64d27687379a262ef3684c7e7951d73d5242f3aaa800d0f7c',
    # V2，回撤上限沿用训练对照，最低改善 0.002
    'a3159b99743472bbdb6ec870de1a911971300debd2ef9609f5c1cf3419f323a6':
        'c78208d18915f2499b5cf1d9ea9865a4c7c1d80a0523c0e615b4626285970ad3',
}


def model_protocol(current: str) -> str:
    """只匹配完整指纹，代码或任务约束再次变化时自动失效。"""
    return _MODEL_VERSIONS.get(current, current)
