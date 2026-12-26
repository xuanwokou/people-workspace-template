# 面向对象开发指南

项目保留两个独立 Flask 应用，各自通过 `create_app` 创建。共用配置由根目录加载。员工模块持有员工主档，合同模块通过只读接口按 UUID 查询公开目录字段，分别使用 SQLite 与 SQLAlchemy 存储。两个应用使用不同进程，避免同名模块和请求上下文相互影响。

## 先找到要改的对象

| 要修改的内容 | 对象与入口 | 直接运行的验证 |
|---|---|---|
| 配置格式、校验和缩写 | [WorkspaceProfile](template_core.py) | [配置与复刻测试](tests/test_template_factory.py) |
| 复制项目或导出 ZIP | [ProjectTemplate.create](new_project.py) 和 [文件清单](template-files.txt) | 二次复刻、私有文件隔离和拒绝覆盖 |
| 启动顺序、数据目录和端口 | [Workspace、Service](workspace.py) | [HTTP 联调测试](tests/test_workspace.py) |
| 员工表单校验、公开字段、写入与版本冲突 | [StaffPolicy、StaffRepository](staff-system/staff_repository.py) | [配置与导入](staff-system/tests/test_template.py)、[批量导入](staff-system/tests/test_bulk_import.py) |
| 受限资料和证件清单 | [staff_profile.py](staff-system/staff_profile.py) 和 [schema.sql](staff-system/schema.sql) | [员工字段测试](staff-system/tests/test_updated_fields.py) |
| 合同日期、类型、历史分类 | [ContractPolicy](contracts-system/contract_policy.py) 与 [Contract](contracts-system/models.py) | [合同对象测试](contracts-system/tests/test_reuse.py) |
| 换接员工数据源 | [StaffDirectory](contracts-system/employee_service.py) | [目录接口测试](contracts-system/tests/test_employee_integration.py) |
| 文件格式、存储和下载 | [PdfStore](contracts-system/attachment_store.py) | [文件权限测试](contracts-system/tests/test_security.py) |

## 示例一　复用一套配置生成两份互不影响的项目

保存为根目录下的临时 Python 脚本并运行。即使母版目录已经用过，这个例子仍从中性配置开始。端口各不相同，适合同时启动。

```python
from new_project import ProjectTemplate

template = ProjectTemplate()
for i in range(2):
    template.create(
        f"../sample-{i + 1}",
        name=f"示例空间 {i + 1}",
        staff_port=6200 + 2 * i,
        contracts_port=6201 + 2 * i,
        expiry_days=14,
        references={
            "departments": {"support": "支持部"},
            "positions": {"specialist": "专员"},
            "locations": {"remote": "远程"},
        },
    )
```

## 示例二　独立验证一条合同规则

在 `contracts-system` 下执行下面的 Python 代码。业务对象接收日期参数，可以在测试里固定当天日期。

```python
from datetime import date
from contract_policy import ContractPolicy

policy = ContractPolicy(expiry_days=14, contract_types=("固定期限", "长期"))
policy.validate_type("固定期限")
state = policy.status_on(date(2026, 1, 1), date(2026, 1, 20), date(2026, 1, 6))
assert state == "Expiring Soon"
```

已有配置能控制提醒天数。如果还要加入新状态，修改 `ContractPolicy.status_on`，同步检查统计、筛选、前端显示及测试。调整分类时保留历史数据的读取能力。

## 示例三　增加受限字段

以人员档案的内部备注为例。先在 `staff_details` 新增字段，为已存在的数据库补齐 `db.init_db` 中的迁移和版本检查，并更新 `manage.py` 的备份验证。再在 `staff_profile.py` 定义字段名、标签、显示分组、长度上限及保存规则。表单、详情和批量导入分别检查，避免自动进入导入、导出或共享 API。测试至少覆盖管理员能编辑、Viewer 无法读取、合同模块的员工响应不含该值。

## 二次开发约定

- 配置字段新增时同时维护 `WorkspaceProfile.from_dict`、`defaults.json`、项目的 `workspace.json` 与配置测试。代码或资源文件新增时也更新 `template-files.txt`，每行一个相对路径，使用正斜杠。
- 员工写入事务由调用方管理，使主档、文档状态和审计变更一同提交。使用 `StaffRepository.update` 时传入读取时的版本号，避免覆盖并发编辑。
- 合同模块的 `StaffDirectory(fetch)` 按请求缓存目录快照。接入其他服务时可以替换读取函数，保留 UUID、字段白名单、分页与错误处理。接口不可用时停止依赖目录的录入操作。
- 运行 `workspace.py test` 会依次启动两个模块的测试和根目录测试。请使用安装过依赖的虚拟环境解释器。测试使用虚构账号、临时文件和临时端口，建议在新生成的副本上执行。
