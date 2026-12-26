# People Workspace · 员工与合同管理模板

Reusable local Flask workspace for staff records, contracts and personnel documents. Requires Python 3.11+ and uses SQLite. Run `python setup_workspace.py`, then `.venv/bin/python workspace.py run` on macOS or Linux. On Windows, double-click `Start.bat`. Both modules start with empty databases. See the [MIT License](LICENSE).

用同一套 Python 源码建立多个独立项目。每份副本有自己的员工库、合同库、附件、管理员和会话。界面沿用英文，支持中文名称、部门、岗位与分类。默认空库，无预设账号。

## Windows 快速开始

1. 把模板解压到本地目录。建议使用 Python 3.12，最低版本为 3.11。**保留一份未使用的母版**。
2. 在母版双击 **New_Project.bat**。输入新目录，例如 `..\team-a`，再输入工作区名称。支持空格和中文。目录需要尚未创建。直接使用母版时可跳过这一步。
3. 打开**新目录**的 `workspace.json`，按需改名称、主题色、部门等。保存为 UTF-8。首次建库前填好部门、岗位和地点。直接使用 Git 仓库时，先运行 **Setup.bat**，它会从 [默认配置](defaults.json) 生成本地配置。
4. 在**新目录**双击 **Start.bat**。首次会创建 `.venv` 并联网安装依赖。保留窗口，按提示打开浏览器。需要单独安装或检查依赖时使用 **Setup.bat**。
5. 先到 [员工模块初始设置](http://127.0.0.1:5055/setup) 创建管理员。启动器会继续启动合同模块，再到 [合同模块初始设置](http://127.0.0.1:5000/setup) 创建该模块的管理员。两个模块分别登录，密码长度为 12 至 128 个字符。设置页在创建首个账号后关闭。
6. 再次使用时双击 **Start.bat**，访问 [员工入口](http://127.0.0.1:5055/) 和 [合同入口](http://127.0.0.1:5000/)。改过端口时以启动窗口显示的地址为准。按 Ctrl+C 停止服务。

## 每个项目改哪里

| workspace.json 字段 | 作用 | 生效时间 |
|---|---|---|
| `name` | 工作区名称，最多 60 个字符。侧栏自动取首字作为缩写 | 重启 |
| `accent` | 按钮与链接主色，使用深色六位十六进制颜色，例如 `#2455A5`，便于阅读白色文字 | 重启 |
| `staff_port`、`contracts_port` | 取 1024 至 65535 之间的不同整数。多套同时运行时每套使用不同的一对端口 | 重启 |
| `references.departments`、`positions`、`locations` | 初始部门、岗位、地点。左侧是稳定代码，右侧是显示名称 | 仅首次建库。之后在员工模块的 Reference data 编辑 |
| `contract_types`、`document_types` | 合同和人事文件的可选分类，各至少一项。更名不会批量改写历史记录 | 重启 |
| `expiry_days` | 到期提醒天数，默认 30，含边界当天。0 表示只提醒当天到期的合同 | 重启 |

例如，保留其他字段，只替换 `references` 的值即可建立一套小团队的目录。

```json
{
  "departments": {"product": "产品部", "engineering": "研发部"},
  "positions": {"lead": "负责人", "engineer": "工程师"},
  "locations": {"office": "办公室", "remote": "远程"}
}
```

代码使用小写英文字母开头，可带数字和下划线。同组代码和显示名称应分别唯一。员工的用工形式保留 Full-time、Part-time、Internship 三种，与合同类型分别维护。

## 命令行复刻

在母版根目录运行。创建副本、检查配置和打包只依赖 Python 标准库。

```powershell
python workspace.py new ../team-b --name "示例团队" --accent "#146155" --expiry-days 14 --staff-port 6101 --contracts-port 6102
python workspace.py validate --config ../team-b/workspace.json
python workspace.py new ../clean-template.zip
```

- `new` 默认从 [defaults.json](defaults.json) 读取中性配置，不会继承当前项目的 `workspace.json`。如需主动复用一份配置，可追加 `--config 文件路径`，命令行参数会覆盖其中对应字段。
- 输出路径以 `.zip` 结尾时生成压缩包，其余路径生成目录。已有目标不会被覆盖。每份新目录也能继续生成副本。
- 生成器只复制 [template-files.txt](template-files.txt) 列出的源码和说明，另外生成本地配置与忽略规则。数据库、附件、密钥、缓存、旧账号和临时文件均不在清单中。请把定制内容留在 `workspace.json`。若手工把客户信息写入源码、测试、说明或 `defaults.json`，生成器会照原样复制这些文件。分享前应检查修改过的源码。
- 通过 Git 克隆时，首次运行 `python setup_workspace.py` 会在缺少 `workspace.json` 时从默认配置生成它。切勿把密码、密钥或个人资料写入配置。

## 验收一次完整流程

1. 在员工模块打开 **Staff directory → Add staff member**，用虚构姓名和编号创建一人。也可以从 **Bulk import** 下载空白模板，填写 CSV 或 XLSX 后预览并确认。批量导入仅新增记录，每批最多 500 人，文件不超过 2 MiB。Masterlist preview 只检查字段和数据质量。
2. 从员工详情进入 **View contracts**，登录合同模块，在 **Contract Management** 新增合同。结束日期选在提醒期内，检查状态 **Expiring Soon**。合同、员工档案和人事文件由稳定的 UUID 关联，改员工编号后关联保留。
3. 用 Viewer 验证只读视图。管理员与 HR 可按模块权限维护记录。合同附件与人事文件仅接受 10 MiB 以内的 PDF，程序只做格式检查。员工清单中的外部链接默认关闭，可在启动前用环境变量 `STAFF_DOCUMENT_HOSTS` 指定批准的 HTTPS 域名，以逗号分隔。
4. 再用 **New_Project.bat** 生成另一个目录。第一次打开应进入管理员设置，员工目录为空。

合同列表按可用宽度切换显示方式。宽屏下每份合同占一行，窄屏下按合同分组显示字段。编号、日期和状态保持完整，超长内容可以在列表或对应字段内横向滚动。点击员工姓名查看档案，点击 **Details** 打开合同。

## 数据目录与开发

启动器默认只监听本机。它把员工数据库和会话密钥放在 `private/staff/`，把合同数据库、附件、密钥和本机只读接口令牌放在 `private/contracts/`。员工接口令牌有效期为 90 天，失效时重新运行启动器可重新签发。不要直接压缩已用项目。备份时先停止服务，单独保护整个 `private/` 和项目配置。配置、源码与业务数据有不同的保管需求。

这是本地运行模板。请将真实数据放在已批准、非同步的私有目录。可用下列命令固定专用目录，之后每次启动沿用同一路径。多个项目应分别指定不同目录。生产部署另需完成权限、网络、备份恢复和业务验收。

```powershell
python setup_workspace.py
.\.venv\Scripts\python.exe workspace.py run --data-dir "D:\PrivateData\team-a"
```

macOS 或 Linux 使用 `python3 setup_workspace.py` 安装，再运行 `.venv/bin/python workspace.py run`。在 Windows 上运行 `.\.venv\Scripts\python.exe workspace.py test` 可执行自动化测试，测试使用临时数据和中性配置，需要允许本机回环端口。更多扩展示例见 [面向对象开发指南](DEVELOPMENT.md)。
