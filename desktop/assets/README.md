# 图标与光标资源

本目录的资源全部由仓库内脚本生成，不包含从其他软件复制或提取的素材：

| 生成脚本 | 输出 | 数量 |
|---|---|---:|
| `desktop/make_dev_icons.py` | `devices/*.png`（设备图标及 2x / 小尺寸 / 兼容别名） | 56 |
| `desktop/make_ui_icons.py` | `toolbar/*.png`（工具栏线性图标） | 24 |
| `desktop/make_cursor.py` | `cursor_plug.png`（连线水晶头光标图） | 1 |
| `desktop/make_fiber_cursor.py` | `fiber_cursor.png`、`fiber_cursor.cur`（光纤光标预览与 Windows 光标） | 2 |
| `desktop/make_app_icon.py` | `app_icon.png`（README 图标源图）、`app_icon.ico`（程序与安装器多尺寸图标） | 2 |

重新生成（需要 Pillow）：

```bash
python desktop/make_dev_icons.py
python desktop/make_ui_icons.py
python desktop/make_cursor.py
python desktop/make_fiber_cursor.py
python desktop/make_app_icon.py
```

脚本是确定性的，重复运行应得到相同 PNG/CUR 内容。
