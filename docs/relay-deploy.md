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
   # 应该看到 home-relay-windows-amd64.exe 和 home-relay-linux-amd64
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
3. 点「下一步」，选择中转电脑的系统（Windows / Linux）。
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

- 这是图形程序，双击后没有黑窗口是正常的。
- 日志在 `%LOCALAPPDATA%\HomeRelay\home-relay.log`。
- 程序**不会开机自启**，需要时手动双击。要开机自启，可把快捷方式放进「启动」文件夹或用任务计划程序。
- 安装文件里已经内置配置，不需要 `config.json`。

验证端口：

```bash
# 在另一台能访问 IPv6 的机器上执行
nc -6 -z -G 6 你的家里IPv6 443 && echo OK
```

---

## 三、部署到 Linux 中转机

1. 在面板部署页复制命令，粘贴到中转 Linux 上执行（需要 root）：

   ```bash
   curl -fsSL '面板给出的下载地址' -o home-relay && chmod +x home-relay
   sudo ./home-relay install
   ```

2. `install` 会自动：
   - 检查内置配置；
   - 把程序复制到 `/usr/local/bin/home-relay-<名称>`；
   - 写入 `/etc/systemd/system/home-relay-<名称>.service`；
   - `enable --now` 并立即启动。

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

---

## 四、再加一台新电脑作为中转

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

## 五、客户端导入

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

## 六、验证是否真的走中转

1. 面板上该中转显示「在线」。
2. 客户端选中 `🏠 名称`，打开代理。
3. 浏览器访问：

   ```
   https://ip.sb
   ```

   显示 **VPS 的 IP** 即成功；学校/公司侧看到的是家里的 IPv6。

不要只看客户端的「延迟测试」：Clash 的测速接口有时误报超时，即使真实流量正常。以 ip.sb 为准。

---

## 七、常见问题

| 现象 | 可能原因 | 处理 |
|---|---|---|
| 面板一直「等待接入」 | 程序没运行 / 服务没启动 / 上报失败 | Windows 看日志文件；Linux 看 `journalctl -u home-relay-<名称>` |
| 日志出现 `401 token 无效` | 安装文件对应的中转已被删除，或面板读不到中转记录 | 在面板重新添加中转并重新下载安装文件 |
| 节点出现但一直超时 | Clash IPv6 开关没开 | 设置 → Clash 设置 → IPv6 打开 |
| 手机流量能用、校园网不能用 | 学校网络没有 IPv6 或限制入站/端口 | 换网络测试；确认手机能拿到 IPv6 |
| 手机和电脑都连不上 | 防火墙没放行 443、路由器拦了 IPv6 入站、运营商封 443 | 用 `nc -6` 从外网测；检查防火墙和路由器 |
| 之前能用，突然全超时 | 家里 IPv6 前缀变了，固定 IPv6 已过期 | 查新的固定地址，面板改掉后重新生成安装文件 |
| 节点列表里没有 `🏠` | 订阅没更新 / 中转不在线 / 没分配该用户 / 客户端格式旧 | 更新订阅；确认面板在线与用户分配；Shadowrocket 需用 v2ray 订阅 |
| Windows 双击没反应 | 图形程序无控制台窗口 | 看 `%LOCALAPPDATA%\HomeRelay\home-relay.log` |
| 启动失败提示端口占用 | 443 被其他程序占用 | 停掉占用 443 的程序 |
| Linux 服务起不来 | 配置/权限/端口问题 | `systemctl status`、`journalctl -u` 查看具体报错 |

---

## 八、安全与限制

- 中转是**透明**的，自身不做认证；安全边界仍然是 VPS 上的 VLESS UUID + Reality。别人扫到家里 443 也连不上代理。
- 家里的 IPv6 和 443 会暴露在公网，扫描器会来敲，这是正常现象；没有密钥无法利用。
- 学校/公司能看到的是**家里 IPv6**，不是 VPS；网站看到的是 VPS。
- 家里上传带宽是瓶颈，客户端上下行都要经过家里。
- 只转发 **TCP**；Hysteria2 的 QUIC（UDP）不走中转，请使用 VLESS 节点。
- 家里电脑不能睡眠，否则中转断开。
- 改固定 IPv6、改用户名等配置后，必须**重新生成并替换安装文件**，旧文件里的配置不会自动更新。

---

## 九、在新 VPS 上部署整套服务

如果要在另一台 VPS 从零部署（面板 + 中转功能），一条命令即可。

1. 用 fork 的 main 安装（与当前线上环境一致）：

   ```bash
   curl -fsSL https://raw.githubusercontent.com/serendip215-cell/hy2-allin-one/main/hy2.sh -o hy2.sh
   sudo HY2_REPO=serendip215-cell/hy2-allin-one HY2_REPO_REF=main bash hy2.sh install
   ```

   安装程序会同时把两个中转安装文件放到 `/var/lib/hy2-aio/relay/`，不需要再手动拷贝。完成后用 `hy2 panel` 查看面板地址和账号。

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
   sudo systemctl restart hy2-aio
   ```

4. 打开面板 → 添加用户 → 中转代理 → 添加中转，继续按本文前面的步骤部署。

5. 以后的升级：

   ```bash
   sudo hy2 upgrade && sudo hy2 restart
   ```

   升级面板不会删除 `/var/lib/hy2-aio/relay` 里的安装文件，并会自动刷新为新版本。

---

## 十、手动部署（不使用面板）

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

## 十一、变更与卸载

- **改固定 IPv6 / 名称 / 用户**：在面板「设置」里改；IPv6 改完后重新下载安装文件并替换。
- **更新中转程序**：面板「部署」重新生成，按原系统步骤覆盖安装；Linux 直接重新执行安装命令即可。
- **删除中转**：面板中转代理 → 删除；同时停止并删除中转电脑上的程序（Windows 结束进程，Linux `sudo home-relay-<名称> uninstall`）。
- **停止使用**：删除中转和对应节点即可；不影响 VPS 上原有的 HY2/VLESS 节点。
