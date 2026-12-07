# 中转代理部署教程（HomeRelay）

把家里的 IPv6 当作中转站：客户端连家里，家里把 TCP 原样转发到 VPS，VPS 再访问互联网。学校/公司网络只能看到家里的 IPv6，网站看到的是 VPS 的 IP。

```
手机 / 电脑 Clash
   │  连接 家里 IPv6:443
   ▼
家里电脑（HomeRelay，透明 TCP 转发）
   │
   ▼
VPS（VLESS+Reality，默认 8443）
   │
   ▼
网站
```

中转程序不解析流量、不保存 VPS 密钥、不改系统路由；只监听一个 TCP 端口，把连进来的连接转发给 VPS。家里电脑自己的上网流量不受影响。

---

## 部署前检查

1. VPS 上的 HY2 AIO 面板能正常打开，并且版本包含「中转代理」页面。
2. 检查 VPS 上是否已有安装文件：

   ```bash
   ls -l /var/lib/hy2-aio/relay/
   # 应该看到 home-relay-windows-amd64.exe、home-relay-linux-amd64
   # 和 home-relay-linux-arm64
   ```

   新版本安装或 `hy2 upgrade` 时会自动放入；如果为空，先看本文最后的「在新 VPS 上部署整套服务」。

3. 中转电脑有公网 IPv6（Windows 或 Linux 都行）。
4. 中转电脑的 **TCP 443 没有被其他程序占用**。

---

## 一、在面板添加中转

1. 打开面板 → 中转代理 → 添加中转代理。
2. 填写：
   - **名称**：例如 `home`。客户端里会显示成 `🏠 home`。
   - **固定 IPv6**：建议填写家里那个固定不变的地址，详见下一节；不知道就先留空。
   - **分配给用户**：勾选能看到这个节点的用户；不勾选 = 所有用户。
3. 点「下一步」，选择中转电脑的系统（Windows / Linux / Linux ARM64 / OpenWrt）。
4. 按页面给出的步骤部署。部署成功后，面板状态会从「等待接入」变成「在线」。

一个用户可以被分配到多个中转；客户端订阅里会出现多个 `🏠 名称` 节点。

### 固定 IPv6 填什么

家里 Windows 通常同时有好几个 IPv6，其中「临时地址」后缀随机、会变化。程序自动检测时可能挑到临时地址，导致节点地址漂移，所以建议填固定地址。

Windows 上查固定地址（PowerShell）：

```powershell
Get-NetIPAddress -AddressFamily IPv6 |
  Where-Object { $_.PrefixOrigin -eq "RouterAdvertisement" -and $_.SuffixOrigin -ne "Random" } |
  Select-Object IPAddress, InterfaceAlias
```

Linux 上查（不要选带 `temporary` 标记的）：

```bash
ip -6 addr show scope global
```

规则：

- **留空**：代理机每 30 秒自动检测并上报，地址变了能自动跟上，但可能报成临时地址。
- **填了**：代理机固定上报这个地址。以后家里 IPv6 前缀变了，要回到面板改成新地址，再重新生成安装文件。

---

## 二、部署到 Windows 中转机

### 命令安装或更新（推荐）

在面板部署页复制 Windows 命令，粘贴到中转机的 PowerShell 执行。命令会：

1. 从面板下载当前配置的安装文件到临时目录；
2. 自动找到正在运行的中转（监听 443），停止、替换并启动；
3. 新机器没有旧版本时，安装到 `%LOCALAPPDATA%\HomeRelay\home-relay.exe`。

安装前还会扫描其他 `home-relay*.exe` 进程，结束旧实例并删除默认目录或旧计划任务指向的旧程序，避免换 VPS/换名字后留下重复程序。旧版本是以管理员权限启动的，第一次替换会弹一次 UAC，点「是」即可。命令里包含中转 Token，**不要公开发出去**。以后更新也运行同一条命令，不需要再去面板生成新链接。

部署页有「安装目录（可选）」输入框：留空 = 自动（推荐）；填 `D:\home-relay` 后点「生成命令」，命令会自动带上这个路径，程序就装到该目录。这里只改程序最终位置，临时下载文件仍在 `%TEMP%`，不会和安装目录混在一起。

如果中转没有在运行，命令会按「新机器」处理，安装到默认目录。想更新原来的目录，优先用上面的「安装目录」输入框；也可以手动在命令最后加上路径，例如 `... install "C:\Users\你的用户名\home-relay"`。

也可以继续用下面的手动方式。

### 手动下载安装

1. 在面板部署页点「下载 Windows 安装文件」，得到一个 `home-relay-xxx.exe`。
2. 把文件拷到中转电脑任意目录，双击运行。
3. 第一次运行 Windows 会弹出防火墙提示：勾选「专用网络」，点「允许访问」。
4. 如果没弹窗或点错了，用**管理员 PowerShell** 补一条规则：

   ```powershell
   New-NetFirewallRule -DisplayName "HomeRelay" -Direction Inbound -Protocol TCP -LocalPort 443 -Action Allow
   ```

5. 路由器/光猫要允许到这台电脑的 IPv6 入站 TCP 443。IPv6 没有 NAT，**不需要端口映射**，只需要防火墙放行；多数家用路由器默认允许。
6. 回到面板，状态变成「在线」即部署成功。

说明：

- 这是图形程序，双击后没有黑窗口是正常的。**启动成功会弹出一个 8 秒自动关闭的提示框**，写明监听地址、转发目标和日志位置。
- 如果已经有一个实例在运行，再双击会弹出「HomeRelay 已经在运行」的提示并直接退出，不会重复转发。
- 日志写在 **exe 同目录**的 `home-relay.log`（例如 `C:\Users\oo\home-relay\home-relay.log`）。如果程序所在目录不可写（例如 Program Files），会自动改写到 `%LOCALAPPDATA%\HomeRelay\home-relay.log`。日志超过 10 MiB 自动轮转，保留最近 3 个备份（`.1`/`.2`/`.3`），不需要手动清理。
- 程序**不会开机自启**，需要时手动双击。要开机自启，可把快捷方式放进「启动」文件夹或用任务计划程序。
- 安装文件里已经内置配置，不需要 `config.json`。

验证端口：

```bash
# 在另一台能访问 IPv6 的机器上执行
nc -6 -z -G 6 你的家里IPv6 443 && echo OK
```

---

## 三、部署到 Linux 中转机

1. 在面板部署页复制命令，粘贴到中转 Linux 上执行（需要 root）。命令里包含中转 Token，**不要公开发出去**：

   ```bash
   curl -fsSL -H 'Authorization: Bearer <token>' \
     'https://面板地址/s/relay/self-update?os=linux' -o /tmp/home-relay
   chmod +x /tmp/home-relay
   sudo /tmp/home-relay install
   ```

2. `install` 会自动：
   - 检查内置配置；
   - 把程序复制到 `/usr/local/bin/home-relay-<名称>`；
   - 写入 `/etc/systemd/system/home-relay-<名称>.service`；
   - 设置开机启动并 `systemctl restart`，立即启动或重启服务。

   以后更新时重新执行同一条命令即可：会先清理其他 `home-relay-*` 服务，再替换并重启当前服务。同名直接覆盖，不同名先卸载旧的。

3. 如果开了防火墙，放行 TCP 443：

   ```bash
   # ufw
   sudo ufw allow 443/tcp

   # firewalld
   sudo firewall-cmd --permanent --add-port=443/tcp && sudo firewall-cmd --reload
   ```

4. 路由器/光猫同样允许 IPv6 入站 TCP 443。

5. 查看服务与日志：

   ```bash
   systemctl status home-relay-<名称>
   journalctl -u home-relay-<名称> -f
   ```

6. 卸载：

   ```bash
   sudo home-relay-<名称> uninstall
   ```

安装文件同样内置配置，不需要额外配置文件。

说明：

- `install` 成功后会在终端打印「已安装并启动（或重启）」；手动前台运行时，终端或 `journalctl` 会显示 `HomeRelay 已启动`。Linux 默认用 journald，日志轮转由系统负责；如果手动配置了 `log_file`，文件超过 10 MiB 会自动轮转并保留 3 个备份。
- 如果同一台机器上已经有一个实例占用 443，再次启动会提示「监听地址已被占用，可能已经在运行」并正常退出，不会重复转发。

---

## 四、部署到 OpenWrt / ARM64 路由器

适合 Netcore N30 Pro 这类 ARM64、ImmortalWrt/OpenWrt 路由器。面板部署页选 **Linux ARM64 / OpenWrt**，复制命令，在路由器的 SSH 里用 root 执行（不需要 `sudo`）：

```bash
curl -fsSL -H 'Authorization: Bearer <token>' \
  'https://面板地址/s/relay/self-update?os=linux-arm64' -o /tmp/home-relay
chmod +x /tmp/home-relay
/tmp/home-relay install
```

`install` 会：

- 检查内置配置；
- 把程序复制到 `/usr/bin/home-relay-<名称>`；
- 写入 procd 启动脚本 `/etc/init.d/home-relay-<名称>`；
- 写入 LuCI 页面（`服务 → HomeRelay`）；
- 设置开机启动并重启服务。

安装前会先停掉并删除其他 `home-relay-*` 的 procd 服务、启动脚本和旧程序；同名安装直接覆盖重启，不同名先卸载旧的。

装完后：

1. 打开 LuCI → **服务 → HomeRelay**，能看到运行状态、监听地址、转发目标、公网 IPv6 和最近日志；可以启动、停止、重启。
2. 日志也可以直接在 SSH 里看：

   ```bash
   logread -e home-relay
   ```

3. 卸载：

   ```bash
   /usr/bin/home-relay-<名称> uninstall
   ```

### 443 端口与防火墙

- 中转固定监听 TCP 443。当前 LuCI 只监听 80 时不用改；如果 LuCI 的 HTTPS 也在 443，先把 uhttpd 的 HTTPS 端口改成 8443（LuCI → 网络 → uHTTPd，或改 `/etc/config/uhttpd` 后 `/etc/init.d/uhttpd restart`）。
- 在 LuCI → 网络 → 防火墙 → 通信规则里放行 **WAN 入站 TCP 443**。IPv6 没有 NAT，不需要端口映射。
- 如果装了 OpenClash/PassWall，确认路由器自身到 VPS:8443 的流量不被代理规则拦截；必要时在插件里把 VPS IP 设为直连。
- 校园网/公司网暂时没有公网 IPv6 时，服务能启动，但外面连不进来；换到有 IPv6 的宽带后会自动检测并上报。校园网 Wi-Fi 有 IPv6 不代表路由器的 PPPoE 有线链路也有 IPv6，二者是不同接入方式。

---

## 五、再加一台新电脑作为中转

步骤和第一台完全一样，只是在面板里**新建一个中转**（不要复用旧的）：

1. 中转代理 → 添加中转代理。
2. 名称换一个，例如 `home2`（客户端会显示 `🏠 home2`）。
3. 选择新电脑的系统，按对应步骤部署。
4. 每台中转都可以单独选择分配给哪些用户。

注意：

- 同一台电脑上只能跑一个中转，因为都监听 443。不同电脑之间互不影响。
- 面板目前把中转端口固定为 443，暂不在界面里开放修改。
- 两台中转各自有独立 Token；删除面板里的某个中转后，它对应的旧安装文件会失效（日志报 401），需要停止并删除那台机器上的程序。

---

## 六、客户端导入

节点只会出现在**在线**且**分配给了该用户**的订阅里。

### Clash / Clash Verge / FlClash

1. 面板 → 用户管理 → 对应用户 → 「Clash 订阅」→ 二维码导入。
2. 客户端更新订阅。
3. 节点列表出现 `🏠 名称`，选中即可。

注意：**Clash Verge 必须打开 IPv6 开关**（设置 → Clash 设置 → IPv6），否则 IPv6 节点会报 `dns resolve failed: ip version error`。

### Shadowrocket / v2rayN / NekoBox

1. 面板 → 用户管理 → 对应用户 → 「v2ray 订阅」→ 二维码导入。
2. 更新订阅。
3. 节点列表出现 `🏠 名称`。

### sing-box

当前 sing-box 格式的订阅还没有注入中转节点，暂时用 Clash 或 v2ray 格式的客户端。

---

## 七、验证是否真的走中转

分两层看：**网站看到什么**、**学校/公司线路看到什么**。只访问 ip.sb 只能证明第一层。

### 1. 网站看到的出口 IP

1. 面板上该中转显示「在线」。
2. 客户端选中 `🏠 名称`，规则模式，打开代理；Clash Verge 记得开 IPv6。
3. 浏览器访问：

   ```
   https://ipinfo.io/ip
   https://ip.sb
   ```

   显示 **VPS 的 IP** 即成功。

不要只看客户端的「延迟测试」：Clash 的测速接口有时误报超时，即使真实流量正常。以真实网页为准。

### 2. 校园网线路上看到的目的地址

以 macOS 为例，先确认当前 Wi-Fi 网卡（一般是 `en0`，不确定就用 `-i any`）：

```bash
sudo tcpdump -n -i en0 'tcp port 443 and tcp[tcpflags] & tcp-syn != 0'
```

然后打开一个国外网站。正常应只看到：

```
2409:8a70:c640:3da0:f820:a9a1:a830:2.443
```

也就是只连家里 IPv6 的 443，**不应出现 VPS 的 IP**。

如果看到 `xxx.xxx.xxx.xxx.443` 的 `Flags [S]` 反复重传、没有回应，说明有程序绕过代理直连，并被校园网挡住；常见原因是没开 TUN 模式，或某个后台程序不遵守系统代理。

### 3. 确认没有直连 VPS

把 `<VPS_IP>` 换成面板/代理所在 VPS 的 IP：

```bash
sudo tcpdump -n -i en0 'host <VPS_IP> and tcp port 443'
```

保持抓包，浏览几个国外网站：

- 全程没有输出：没有直连 VPS 的浏览流量，验证通过。
- 偶尔出现几行：大概率是 Clash 更新订阅（面板域名指向 VPS），属于正常。
- 持续大量输出且和浏览节奏一致：有流量泄漏，先开 TUN 或排查对应程序。

### 4. 确认家里中转在工作

浏览的同时看中转机日志。

Windows（在 exe 所在目录执行；若不在该目录，把路径换成实际位置）：

```powershell
Get-Content .\home-relay.log -Tail 20
```

如果程序目录不可写而回退到了 AppData，则用：

```powershell
Get-Content "$env:LOCALAPPDATA\HomeRelay\home-relay.log" -Tail 20
```

Linux：

```bash
journalctl -u home-relay-<名称> -n 20
```

应出现同一时间的「连接打开」，并带上下行字节数。

注意：日志里的来源地址可能和客户端本地 IPv6 不同。部分校园网/公司网出口会做 IPv6 地址转换（NAT66），家里看到的是转换后的地址，这不影响判断。

### 5. 从 VPS 侧确认

```bash
sudo ss -tn '( sport = :8443 )'
```

到 8443 的来源应该是家里中转的 IPv6，而不是校园网/公司网的客户端地址。

### 6. 可选的泄漏检查

代理开着访问：

- `https://test-ipv6.com`：不应出现校园网/公司网的 IPv6
- `https://www.dnsleaktest.com`：看 DNS 是否走代理

国内网站本来就是直连，学校/公司看到这些直连是正常的，这是分流设计，不是泄漏。

判断成功的标准只有两条：

1. 国外网站看到的 IP = VPS 的 IP
2. 校园网/公司网线路上只有到家里 IPv6 的连接，没有到 VPS 的浏览连接

### 关于「用户在线」和流量统计

面板用户列表的「在线」、月流量、流量限额和在线设备限制，统计的都是 **Hysteria2**。

走 `🏠 名称` 的流量是 VLESS over TCP，不经过 HY2，所以：

- 用户可能显示「离线」，但中转实际正常工作；
- 中转流量不计入该用户的月流量，也不会触发流量/在线设备限制；
- 判断中转是否工作，应看「中转代理」里的在线状态、连接数，或中转机日志，而不是看用户在线状态。

---

## 八、常见问题

| 现象 | 可能原因 | 处理 |
|---|---|---|
| 面板一直「等待接入」 | 程序没运行 / 服务没启动 / 上报失败 | Windows 看日志文件；Linux 看 `journalctl -u home-relay-<名称>` |
| 日志出现 `401 token 无效` | 安装文件对应的中转已被删除，或面板读不到中转记录 | 在面板重新添加中转并重新下载安装文件 |
| 节点出现但一直超时 | Clash IPv6 开关没开 | 设置 → Clash 设置 → IPv6 打开 |
| 抓包看到直连国外 IP 或直连 VPS | 系统代理模式下有程序绕过代理 | 开启 TUN 模式；用 `lsof -nP -iTCP:443` 或 `nettop -m tcp -P` 查进程 |
| 用户列表显示「离线」，但中转在线 | 用户在线/流量只统计 HY2，走中转的 VLESS 不计入 | 以「中转代理」的在线状态、连接数和日志为准 |
| 手机流量能用、校园网不能用 | 学校网络没有 IPv6 或限制入站/端口 | 换网络测试；确认手机能拿到 IPv6 |
| 手机和电脑都连不上 | 防火墙没放行 443、路由器拦了 IPv6 入站、运营商封 443 | 用 `nc -6` 从外网测；检查防火墙和路由器 |
| 之前能用，突然全超时 | 家里 IPv6 前缀变了，固定 IPv6 已过期 | 查新的固定地址，面板改掉后重新生成安装文件 |
| 节点列表里没有 `🏠` | 订阅没更新 / 中转不在线 / 没分配该用户 / 客户端格式旧 | 更新订阅；确认面板在线与用户分配；Shadowrocket 需用 v2ray 订阅 |
| Windows 双击没反应 | 图形程序无控制台窗口 | 看 exe 同目录的 `home-relay.log`（不可写时在 `%LOCALAPPDATA%\HomeRelay\home-relay.log`） |
| 启动提示「已经在运行」或端口占用 | 已经有一个实例在跑，或 443 被其他程序占用 | 不需要重复启动；确认没有实例后，再检查 443 被谁占用 |
| Windows 运行命令后弹出 UAC | 旧版本是以管理员权限启动的 | 点「是」即可替换；取消则旧版本继续运行，不会中断 |
| 命令下载失败或提示 token 无效 | 面板没升级到支持自更新的版本，或中转已删除 | 先升级面板；删除过中转就重新添加并重新获取命令 |
| Linux 服务起不来 | 配置/权限/端口问题 | `systemctl status`、`journalctl -u` 查看具体报错 |

---

## 九、安全与限制

- 中转是**透明**的，自身不做认证；安全边界仍然是 VPS 上的 VLESS UUID + Reality。别人扫到家里 443 也连不上代理。
- 家里的 IPv6 和 443 会暴露在公网，扫描器会来敲，这是正常现象；没有密钥无法利用。
- 学校/公司能看到的是**家里 IPv6**，不是 VPS；网站看到的是 VPS。
- 家里上传带宽是瓶颈，客户端上下行都要经过家里。
- 只转发 **TCP**；Hysteria2 的 QUIC（UDP）不走中转，请使用 VLESS 节点。
- 家里电脑不能睡眠，否则中转断开。
- 改固定 IPv6、改用户名等配置后，必须**重新生成并替换安装文件**，旧文件里的配置不会自动更新。
- 面板部署页给出的安装/更新命令包含中转 Token，等同于安装文件的下载凭证，不要公开分享。

---

## 十、在新 VPS 上部署整套服务

如果要在另一台 VPS 从零部署（面板 + 中转功能），一条命令即可。

1. 用 fork 的 main 安装（与当前线上环境一致）：

   ```bash
   curl -fsSL https://raw.githubusercontent.com/serendip215-cell/hy2-allin-one/main/hy2.sh -o hy2.sh
   sudo HY2_REPO=serendip215-cell/hy2-allin-one HY2_REPO_REF=main bash hy2.sh install
   ```

   安装程序会同时把三个中转安装文件放到 `/var/lib/hy2-aio/relay/`，不需要再手动拷贝。完成后用 `hy2 panel` 查看面板地址和账号。

2. 已装好的机器补装中转文件：

   ```bash
   sudo hy2 upgrade && sudo hy2 restart
   ```

   升级会重新拉取模块并调用 `install_relay_assets`，把中转文件放到正确位置和权限。

3. 确认：

   ```bash
   ls -l /var/lib/hy2-aio/relay/
   ```

   只有目录为空时才需要手动补齐：

   ```bash
   sudo install -d -o root -g hy2-aio -m 0750 /var/lib/hy2-aio/relay
   sudo install -o root -g hy2-aio -m 0640 home-relay-windows-amd64.exe /var/lib/hy2-aio/relay/
   sudo install -o root -g hy2-aio -m 0640 home-relay-linux-amd64     /var/lib/hy2-aio/relay/
   sudo install -o root -g hy2-aio -m 0640 home-relay-linux-arm64     /var/lib/hy2-aio/relay/
   sudo systemctl restart hy2-aio
   ```

4. 打开面板 → 添加用户 → 中转代理 → 添加中转，继续按本文前面的步骤部署。

5. 以后的升级：

   ```bash
   sudo hy2 upgrade && sudo hy2 restart
   ```

   升级面板不会删除 `/var/lib/hy2-aio/relay` 里的安装文件，并会自动刷新为新版本。

---

## 十一、手动部署（不使用面板）

面板部署是推荐方式。如果只想手动跑，也可以给程序一个外部配置文件：

```json
{
  "listen": ":443",
  "target": "你的VPS_IP:8443",
  "panel_url": "https://你的面板地址",
  "relay_token": "面板生成的中转 Token",
  "relay_name": "home"
}
```

运行并检查配置：

```bash
./home-relay -config config.json -check-config
./home-relay -config config.json
```

手工部署不会自动安装系统服务，需要自己写 systemd 或任务计划程序。

---

## 十二、变更与卸载

- **改固定 IPv6 / 名称 / 用户**：在面板「设置」里改；IPv6 改完后重新下载安装文件并替换。
- **更新中转程序**：在面板「部署」页复制对应系统的命令，重新执行即可。安装前会先清理本机其他 `home-relay-*` 服务/进程：Windows 结束旧的 `home-relay*.exe` 并删除默认目录或旧计划任务指向的旧程序（必要时弹一次 UAC）；Linux 停掉其他 systemd 服务；OpenWrt 停掉其他 procd 服务。同名覆盖重启，不同名先卸载旧的。更新时请用面板命令（先下载到临时目录），不要直接运行安装目录里的程序 `install`，否则可能把正在执行的安装器自己清理掉。
- **删除中转**：面板中转代理 → 删除；同时停止并删除中转电脑上的程序（Windows 结束进程，Linux/OpenWrt `home-relay-<名称> uninstall`）。
- **停止使用**：删除中转和对应节点即可；不影响 VPS 上原有的 HY2/VLESS 节点。
