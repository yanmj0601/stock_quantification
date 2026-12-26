"""单股完整模型的协议版本登记。退出和组合有新成交规则，不适用此登记。

基线 e78b6c3 的执行指纹包含了组合、退出和离线汇总代码。此次修复不改变
完整模型的成交、成本和评分。只为已核验的完整源码及任务门槛延续原版本号，
其余组合一律按新指纹处理。不得从本地课题或用户请求动态添加对应关系。
"""

_MODEL_VERSIONS = {
    # 原单股完整模型
    'b4eee91b91ebb061d75d414631dba5eab6878204b162bb3b750d8533564f4eac':
        'c764be5474fde7967aa90b1d57bd164d13cb408f44901b209941e15d167fae9f',
    # V2，回撤上限 30%，最低改善 0.002
    '4f51df8e1390cf847c6c151f1c2dc98045e5e93d646b2e2243ea2b399e1b9089':
        'ebfb69ac9d3a87b64d27687379a262ef3684c7e7951d73d5242f3aaa800d0f7c',
    # V2，回撤上限沿用训练对照，最低改善 0.002
    '66cacdaa5104e8dc8a459ccfd7f6de4e47eb04bc0a6f89879f65ce25e30bfec4':
        'c78208d18915f2499b5cf1d9ea9865a4c7c1d80a0523c0e615b4626285970ad3',
}


def model_protocol(current: str) -> str:
    """只匹配完整指纹，代码或任务约束再次变化时自动失效。"""
    return _MODEL_VERSIONS.get(current, current)
