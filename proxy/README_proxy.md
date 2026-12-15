# B站出口代理

B站请求从 `proxy/` 里的 mihomo 节点出去。没有 `nodes.json` 时只有本机直连。

## 机密

`proxy/sub_url`、`proxy/sub_url_backup`、`proxy/sub.yaml`、`proxy/mihomo-blue.yaml`、`proxy/mihomo-green.yaml`、`proxy/nodes.json`、`proxy/identities.json` 不进 git。日志和报错里不写订阅地址，只写用了主订阅还是备用订阅。

## 进程

mihomo 只听 127.0.0.1。蓝绿两套，平时只跑一套：

- `mihomo@blue`：节点端口从 8000 起，控制口 9101
- `mihomo@green`：从 8500 起，控制口 9102

其余流量不走这套代理。

## 调度

一个优先级队列，节点空了就接队头。优先级：详情页 1，当季榜 2，其余 3。

每个节点自己限速。出口 IP 相同的节点共用一个令牌桶。参数在 `proxy/scheduler.json`，进程启动时读一次，改完要重启。默认：令牌桶容量 3，每 0.65 秒补一个，每节点同时最多 2 个请求。

412、风控空包、超时（15 秒）、连不上：该节点冷却，30 秒起翻倍，最长 10 分钟，换节点重试。冷却到期先放一个请求试探。后台每 2 分钟巡检冷却中的节点。代理节点全不可用时走直连，并提醒。

连不上本机代理端口不算节点失败：代理节点暂停 10 秒，只走直连，并立刻重读节点表。

## 设备身份

每个节点（含直连）一份 buvid 和 UA，按节点名存在 `proxy/identities.json`。重启和换订阅后，同名节点沿用。删掉这个文件会全部重新申请。

## 刷新

`fj-proxy-refresh.timer` 每 6 小时跑 `gen.py --refresh`。`OnUnitActiveSec=6h` 从上次由 systemd 触发的刷新算起；停掉再打开时靠 `OnActiveSec=6h` 先排一次，否则不会自行排期：

1. 拉主订阅（`sub_url`）。拉失败或没有可用节点，改拉备用（`sub_url_backup`，没有这个文件就放弃）。
2. 在另一套上生成配置并 `mihomo -t`。
3. 起另一套，等端口通，巡检。若用的是主订阅且节点全部不通，停掉这套，改拉备用再走一遍第 2、3 步。
4. 原子替换 `nodes.json`。后端约 30 秒内热加载；同名节点保留冷却和限速，只换端口。
5. 等 90 秒，停旧的一套。

任何一步失败：停掉新的，旧的继续用，`nodes.json` 不动。日志只写「已用主订阅」或「已用备用订阅」，不写地址。

```
python proxy/gen.py --refresh   # 拉订阅并切换
python proxy/gen.py --probe     # 只巡检当前这套，不通的 enabled=false
python proxy/gen.py --status    # 当前是哪套
```

安装定时器：把 `proxy/systemd/` 拷到 systemd 后 enable `fj-proxy-refresh.timer`，再跑一次 `--refresh` 起第一套。
