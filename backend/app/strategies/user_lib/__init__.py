# user_lib — 用户提供的指标策略（Python 版）存放包。
#
# 这里的每个 .py 文件（文件名不以下划线开头）都会被
# backend/app/strategies/user_registry.py 自动扫描、校验并注册进
# USER_STRATEGIES，Magic 编号从 52001 起按文件名排序分配。
#
# 以下划线开头的文件（如 _TEMPLATE.py）是模板/辅助文件，永远不会被注册。
# 本包的 __init__ 故意保持为空：单个策略文件坏掉只会被加载器跳过并记录到
# LOAD_ERRORS，绝不连累整个 App 启动。
