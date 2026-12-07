# 证据：跨两个真实 CLI 入口的分步扰动演练

时间：2026-12-07（剧本固定时间戳用于复勘/收件）
工作目录：`/workspace/cart-cli-perturb/`（运行后可删除，账本为 `*.json`，已被 .gitignore 忽略）
代码：`/workspace/synth_ime/cart.py`（新业务入口）+ `/workspace/synth_ime/cli.py`（既有设备入口，复用其退出计数能力）

## 命令与观测

```bash
export PYTHONPATH=/workspace
W=/workspace/cart-cli-perturb
CART="python3 -m synth_ime.cart --workdir $W"
$CART init
$CART seed-demo                      # 甲 u71227e2aec4a 教 bra ka lo / bra mi po；乙 u7abf164a2910 教 bra ka zu
$CART commission --commission-id CMM-PERT-1 --receipt QS-PERT --day 2026-12-07 \
  --valid-until 2026-12-08T18:00:00 --signed-at 2026-12-07T09:00:00 \
  --item bra:ka=kaq --item bra:mi=miq

# 挪走其中一份来源：用既有的设备 CLI 让甲凭签单令牌退出（精确减扣）
python3 -m synth_ime.cli --db "$W/cart-device.json" exit jia --token "$(python3 -c "print('j'*64)")"
# {"result": "revoked"}
python3 -m synth_ime.cli --db "$W/cart-device.json" counts "bra "
# {"ka": 1}

$CART rereview --commission CMM-PERT-1 --now 2026-12-07T11:00:00
#   C1 eligible in_coverage_partial_source remaining= ['u7abf164a2910']
#   C2 return   usage_absent            remaining= []
#   drift= True  catalog_fp= e78550446a7e（复勘同批快照已导入馆内）

$CART intake --commission CMM-PERT-1 --cataloger cat-li --now 2026-12-07T11:05:00 \
  --revision-id REV-PERT-1
#   processed ok
#   corrected= ['C1']
#   returned= [{'item_id': 'C2', 'code': 'usage_absent',
#     'reason': "bra 用法下的 mi 在当前材料中已不存在：签单时的覆盖来源 ['u71227e2aec4a']
#                已全部交还/退出，其贡献被精确减扣后该词用例消失，退审。"}]

$CART status --commission CMM-PERT-1
# [看板] 已在馆内生效的更正条目：['C1']
# [看板] 当日可继续处理的编目人：['cat-li', 'cat-wang']
#   effective= [('C1', True), ('C2', False)]
#   chain= True
#   slot= REV-PERT-1
```

## 结论

在真实业务入口层面复现了任务核心情节：两人共教的同词 `bra ka`（C1）在一份
来源（甲）交还后，凭剩余来源（乙）仍可正式转到资料馆并生效为 `bra kaq`；
甲独有的 `bra mi`（C2）随来源退出而不再属于委托覆盖，被退审且馆内不生效。
审计哈希链完整，修订槽记录唯一修订 `REV-PERT-1`。

编目人资格单独失效的分支由八幕剧本第四幕与
`tests/test_commission_flow.py::test_revoked_cataloger_blocked_then_other_cataloger_continues`
覆盖（李被 `cataloger_unqualified` 拒、不占槽，王凭同一复勘结果继续受理）。
