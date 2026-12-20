"""管理面功能：AAA、VTY、SSH/STelnet、FTP、虚拟 flash。

交换机和 AC 的命令行共用这一块（实验 17 的步骤 9/10）。
状态存在 cfg.svc 里，跟着配置文件一起保存。

宿主类（SwitchCLI / AcCLI）需要：
- self.cfg、self._p()、self.view、self.editor
- self.peer(ip) -> {"name","cfg","make_cli"} 或 None（由 driver 注入）
"""

import time

WEEK = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _now_str():
    t = time.localtime()
    return (f"{WEEK[t.tm_wday + 1 if t.tm_wday < 6 else 0]} "
            f"{time.strftime('%b %d %Y %H:%M:%S', t)}")


def _mask_len(mask):
    try:
        return sum(bin(int(x)).count("1") for x in str(mask).split("."))
    except ValueError:
        return 24


class SvcMixin:
    """管理面命令的公共实现。"""

    # ---------- 状态 ----------
    def svc(self):
        st = getattr(self.cfg, "svc", None)
        if not isinstance(st, dict):
            st = {}
        for key, default in (("users", {}), ("vty", {}), ("ssh", {}),
                             ("acls", {}), ("ftp", {}), ("files", {}),
                             ("sessions", [])):
            if not isinstance(st.get(key), type(default)):
                st[key] = default
        vty = st["vty"]
        vty.setdefault("auth", "")
        vty.setdefault("proto", "")
        vty.setdefault("priv", 0)
        ssh = st["ssh"]
        ssh.setdefault("stelnet", False)
        ssh.setdefault("port", 22)
        ssh.setdefault("client_first", False)
        ssh.setdefault("users", {})
        ftp = st["ftp"]
        ftp.setdefault("enable", False)
        ftp.setdefault("acl", "")
        if not st["files"]:
            st["files"] = {
                "vrpcfg.zip": {"size": 874, "time": _now_str()},
                "private-data.txt": {"size": 20, "time": _now_str()},
            }
        self.cfg.svc = st
        return st

    def _svc_save(self):
        """服务配置改动后落盘（重启后端不丢）。"""
        try:
            self.cfg.save()
        except Exception:
            pass

    def set_service_mode(self, mode: str) -> None:
        """切换 AAA/vty/ftp/acl 等服务视图，并同步命令树视图。

        服务视图没有完整的 ``self.view`` 切换，单独记在 ``svc_mode``；
        关闭服务视图时回到当前 CLI 视图对应的树视图。
        """
        self.svc_mode = mode
        state = getattr(self, "view_state", None)
        tree = getattr(self, "tree", None)
        service_keys = {"aaa": "aaa", "vty": "user-interface-vty"}
        key = service_keys.get(mode) if mode else None
        if state is not None:
            if key:
                state.set_tree(key)
            else:
                state.sync_from_tree(getattr(self, "view", "user"))
                key = state.tree_view or None
        if tree is not None and getattr(tree, "ok", False) and key:
            tree.sync(key)
        checker = getattr(self, "_assert_view_sync", None)
        if checker is not None:
            checker()

    def svc_init(self, peer=None):
        self.peer = peer
        self.sub = None          # 嵌套的 stelnet 会话（对端命令行）
        self.ask = None          # 正在等回答：{"kind","..."}
        self.set_service_mode("")       # ""/ftp/aaa/vty/acl
        self.svc_acl = ""
        self.svc_ftp_srv = None

    # ---------- 提示符 ----------
    def svc_prompt(self):
        if self.sub is not None:
            return self.sub.prompt()
        mode = getattr(self, "svc_mode", "")
        if not mode:
            return ""
        name = self.cfg.sysname or self._svc_default_name()
        if mode == "ftp":
            return "[ftp]"
        if mode == "aaa":
            return f"[{name}-aaa]"
        if mode == "vty":
            return f"[{name}-ui-vty0-4]"
        if mode == "acl":
            return f"[{name}-acl4-basic-{self.svc_acl}]"
        return ""

    def _svc_default_name(self):
        return "HUAWEI"

    def cmd_aaa(self, node=None, tokens=None):
        """命令树 handler：aaa 进入 AAA 视图（与 svc_execute 行为一致）。"""
        self.set_service_mode("aaa")
        self._p("Enter AAA view.")
        return ""

    # ---------- 入口 ----------
    def svc_execute(self, cmd, toks, line):
        if getattr(self, "sub", None) is not None:
            return self._svc_sub(cmd, toks, line)
        if getattr(self, "ask", None):
            return self._svc_answer(line)
        mode = getattr(self, "svc_mode", "")
        if mode == "ftp":
            return self._svc_ftp_client(cmd, toks, line)
        if mode == "aaa":
            return self._svc_aaa(cmd, toks, line)
        if mode == "vty":
            return self._svc_vty(cmd, toks, line)
        if mode == "acl":
            return self._svc_acl(cmd, toks, line)
        if self.view not in ("user", "system"):
            return False
        return self._svc_command(cmd, toks, line)

    # ---------- 嵌套 stelnet ----------
    def _svc_sub(self, cmd, toks, line):
        sub = self.sub
        if sub.view == "user" and cmd in ("quit", "exit"):
            self._svc_close_sub()
            return True
        sub.execute(line)
        return True

    def _svc_close_sub(self):
        sub = self.sub
        self.sub = None
        if sub is None:
            return
        st = sub.svc()
        name = getattr(sub, "svc_owner", None) or sub.cfg.sysname
        st["sessions"] = [s for s in st["sessions"]
                          if s.get("ref") != id(self)]
        self._p("Info: The max number of VTY users is 5, and the number of "
                "current VTY users on line is 0.")
        self._p("Info: The connection was closed by the remote host.")

    # ---------- 等回答 ----------
    def _svc_answer(self, line):
        ask, self.ask = self.ask, None
        self.editor.secret = False
        kind = ask.get("kind")
        answer = line.strip()
        if kind == "yn":
            if answer.lower().startswith("y"):
                ask["yes"]()
            elif ask.get("no"):
                ask["no"]()
            else:
                self._p("Info: The configuration is not changed.")
            return True
        if kind == "save":
            if answer.lower().startswith("y"):
                self._svc_write_file(ask["file"])
            else:
                self._p("Info: The configuration is not saved.")
            return True
        if kind == "ftp-user":
            self.svc_user_try = answer
            self._p(f"331 Password required for {answer}.")
            self._p("Enter password:")
            self.ask = {"kind": "ftp-pass", "srv": ask["srv"], "user": answer}
            self.editor.secret = True
            return True
        if kind == "ftp-pass":
            self._svc_ftp_login(ask["srv"], ask["user"], answer)
            return True
        if kind == "ssh-user":
            self._p("Enter password:")
            self.ask = {"kind": "ssh-pass", "peer": ask["peer"],
                        "ip": ask["ip"], "user": answer}
            self.editor.secret = True
            return True
        if kind == "ssh-pass":
            self._svc_ssh_login(ask["peer"], ask["ip"], ask["user"], answer)
            return True
        return True

    # ---------- 普通视图里的服务命令 ----------
    def _svc_command(self, cmd, toks, line):
        st = self.svc()
        if cmd == "dir":
            self._svc_dir()
            return True
        if cmd == "save" and len(toks) > 1:
            name = toks[1]
            self._p(f"Warning: Are you sure to save the configuration to "
                    f"flash:/{name}? [Y/N]:")
            self.ask = {"kind": "save", "file": name}
            return True
        if cmd == "install" and len(toks) > 1 and toks[1].lower() == \
                "feature-software":
            self._p("Info: Succeeded in installing the feature software.")
            return True
        if cmd == "aaa":
            self.set_service_mode("aaa")
            self._p(f"Enter AAA view.")
            return True
        if cmd == "user-interface":
            self.set_service_mode("vty")
            return True
        if cmd == "acl" and len(toks) > 1 and toks[1].lower() == "number":
            self.svc_acl = toks[2] if len(toks) > 2 else "2000"
            st["acls"].setdefault(self.svc_acl, [])
            self.set_service_mode("acl")
            self._p(f"Info: The acl {self.svc_acl} is created.")
            return True
        if cmd == "stelnet" and len(toks) > 1 and toks[1].lower() == "server":
            st["ssh"]["stelnet"] = True
            self._p("Info: The STelnet server is enabled.")
            return True
        if cmd == "ssh" and len(toks) > 1:
            return self._svc_ssh_cmd(toks[1:])
        if cmd == "ftp" and len(toks) > 2 and toks[1].lower() == "server":
            return self._svc_ftp_server_cmd(toks[2:])
        if cmd == "ftp" and len(toks) > 1 and toks[1].lower() != "server":
            self._svc_ftp_start(toks[1])
            return True
        if cmd == "stelnet" and len(toks) > 1:
            self._svc_stelnet_start(toks[1], toks[2] if len(toks) > 2 else "")
            return True
        if cmd == "display" and len(toks) > 1:
            return self._svc_display(toks[1:])
        return False

    # ---------- ssh 相关 ----------
    def _svc_ssh_cmd(self, toks):
        st = self.svc()["ssh"]
        head = toks[0].lower()
        if head in ("server", "server-source"):
            if len(toks) > 1 and toks[1].lower() == "port":
                port = int(toks[2]) if len(toks) > 2 else 22
                st["port"] = port
                self._p("Info: Succeeded in changing SSH listening port.")
                return True
            if head == "server-source" or (len(toks) > 1 and
                                           toks[1].lower().endswith("source")):
                self._p("Warning: SSH server source configuration will take "
                        "effect in the next login. Continue? [Y/N]: y")
                self._p("Warning: It expands the range of accessed IP.")
                self._p("Info: Succeeded in setting the source interface.")
                return True
        if head == "client":
            st["client_first"] = True
            return True
        if head == "user" and len(toks) > 1:
            name = toks[1]
            st["users"].setdefault(name, {})
            if len(toks) > 2 and toks[2].lower().startswith("auth"):
                st["users"][name]["auth"] = toks[3] if len(toks) > 3 else \
                    "password"
                st["users"][name]["auth"] = "password"
                return True
            if len(toks) > 2 and toks[2].lower() == "service-type":
                st["users"][name]["service"] = toks[3] if len(toks) > 3 \
                    else "stelnet"
                return True
            self._p(f"Info: Succeeded in adding a new SSH user.")
            return True
        return False

    def _svc_stelnet_start(self, ip, port=""):
        peer = self.peer(ip) if self.peer else None
        self._p(f"Trying {ip} ...")
        self._p("Press CTRL + K to abort")
        if peer is None:
            self._p("Error: Failed to connect to the remote host.")
            return
        sst = peer["cfg"].svc if isinstance(getattr(peer["cfg"], "svc", None),
                                            dict) else {}
        sst.setdefault("ssh", {})
        self._p(f"Connected to {ip} ...")
        self._p("The server's key fingerprint is ssh-ecdsa 521 "
                "QPNMCBM8TFBCWtdi3Z2EliwL6fNLXnBvdjxmC24COsg.")
        self._p("The server is not authenticated. Continue to access it? "
                "[Y/N]:")
        self.ask = {"kind": "yn", "yes": lambda: self._svc_ssh_user_prompt(
            peer, ip)}
        self._svc_pending_peer = peer

    def _svc_ssh_user_prompt(self, peer, ip):
        self._p(f"The server's public key will be saved with the name {ip}. "
                "Please wait...")
        self._p("")
        self._p("Please input the username:")
        self.ask = {"kind": "ssh-user", "peer": peer, "ip": ip}

    def _svc_ssh_login(self, peer, ip, user, password):
        cfg = peer["cfg"]
        st = cfg.svc if isinstance(getattr(cfg, "svc", None), dict) else {}
        ssh = st.get("ssh") or {}
        users = ssh.get("users") or {}
        acct = (st.get("users") or {}).get(user) or {}
        services = acct.get("services") or []
        ok = True
        if not ssh.get("stelnet"):
            self._p(f"Error: Failed to connect to {ip}: The connection was "
                    "refused.")
            return
        if user not in users and user not in (st.get("users") or {}):
            ok = False
        elif acct and acct.get("password") not in (password,):
            ok = False
        elif acct and services and not ("ssh" in services
                                       or "stelnet" in services):
            ok = False
        if not ok:
            self._p(f"Error: Failed to connect to {ip}: The user name or "
                    "password is invalid.")
            return
        sub = peer["make_cli"]() if peer.get("make_cli") else None
        if sub is None:
            self._p("Error: The remote device is not reachable.")
            return
        sub.out = self.out
        sub.editor.out = self.out
        sub.svc_init(self.peer)
        sub.svc_owner = peer["name"]
        st.setdefault("sessions", []).append(
            {"user": user, "addr": self._svc_local_ip(ip) or "-",
             "type": "SSH", "t0": time.time(), "ref": id(self)})
        self.sub = sub
        self._p("")
        self._p("Info: The max number of VTY users is 5, the number of "
                "current VTY users online is 1, and total number of terminal "
                "users online is 2.")
        self._p(f"      The current login time is {_now_str()}.")
        self._p("Warning: The initial password poses security risks.")

    def _svc_ftp_server_cmd(self, toks):
        st = self.svc()["ftp"]
        head = toks[0].lower() if toks else ""
        if head == "enable":
            st["enable"] = True
            self._p("Info: The FTP server is enabled.")
            return True
        if head == "source":
            self._p("Warning: FTP server source configuration will take "
                    "effect in the next login. Continue? [Y/N]: y")
            self._p("Warning: It expands the range of accessed IP.")
            return True
        if head == "acl" and len(toks) > 1:
            st["acl"] = toks[1]
            self._p("Info: The FTP server ACL is set.")
            return True
        self._p("Error: Unrecognized command found at '^' position.")
        return True

    # ---------- ftp 客户端 ----------
    def _svc_ftp_start(self, ip):
        peer = self.peer(ip) if self.peer else None
        self._p(f"Warning: FTP is not secure. Using SFTP is recommended.")
        self._p(f"Trying {ip} ...")
        self._p("Press CTRL + K to abort")
        if peer is None:
            self._p("Error: Failed to connect to the remote host.")
            return
        st = peer["cfg"].svc if isinstance(getattr(peer["cfg"], "svc", None),
                                           dict) else {}
        ftp = st.get("ftp") or {}
        self._p(f"Connected to {ip}.")
        if not ftp.get("enable"):
            self._p("Error: Failed to connect to the FTP server.")
            return
        if not self._svc_acl_allow(peer["cfg"], ip):
            self._p("Error: The FTP connection is denied by the ACL.")
            return
        self.svc_ftp_srv = peer
        self._p("220 FTP service ready.")
        self._p(f"User({ip}:(none)):")
        self.ask = {"kind": "ftp-user", "srv": peer}

    def _svc_ftp_login(self, peer, user, password):
        st = peer["cfg"].svc
        acct = (st.get("users") or {}).get(user) or {}
        services = acct.get("services") or []
        if not acct or acct.get("password") != password:
            self._p("530 Authentication failed.")
            self.svc_ftp_srv = None
            return
        if services and "ftp" not in services:
            self._p("530 Permission denied.")
            self.svc_ftp_srv = None
            return
        self._p(f"230 User logged in.")
        self.set_service_mode("ftp")

    def _svc_ftp_client(self, cmd, toks, line):
        if cmd in ("quit", "exit", "bye"):
            self._p("221 Server closing.")
            self.set_service_mode("")
            self.svc_ftp_srv = None
            return True
        if cmd in ("ascii", "binary"):
            self._p(f"200 Type set to {'A' if cmd == 'ascii' else 'I'}.")
            return True
        if cmd in ("ls", "dir"):
            srv = self.svc_ftp_srv
            files = (srv["cfg"].svc.get("files") or {}) if srv else {}
            for name, info in sorted(files.items()):
                self._p(f"{info.get('size', 0):>10}  {info.get('time', '')}  "
                        f"{name}")
            return True
        if cmd in ("put", "get") and len(toks) > 1:
            self._svc_ftp_transfer(cmd, toks[1])
            return True
        self._p(f"Error: Unrecognized command found at '^' position.")
        return True

    def _svc_ftp_transfer(self, how, name):
        srv = self.svc_ftp_srv
        if srv is None:
            self._p("Error: Not connected.")
            return
        server_files = srv["cfg"].svc.setdefault("files", {})
        if how == "put":
            src = (self.svc().get("files") or {}).get(name)
            if src is None:
                self._p(f"Error: The file flash:/{name} does not exist.")
                return
            self._p("Warning: The file may not transfer correctly in ASCII "
                    "mode.")
            self._p("200 Port command okay.")
            self._p(f"150 Opening ASCII mode data connection for /{name}.")
            self._p("/     100% [***********]")
            self._p("226 Transfer complete.")
            size = int(src.get("size") or 0)
            self._p(f"FTP: {size} byte(s) send in 0.010 second(s) "
                    f"{size * 100:.3f}Kbyte(s)/sec.")
            server_files[name] = {"size": size, "time": _now_str()}
        else:
            src = server_files.get(name)
            if src is None:
                self._p(f"Error: The file /{name} does not exist.")
                return
            self._p("200 Port command okay.")
            self._p(f"150 Opening ASCII mode data connection for /{name}.")
            self._p("226 Transfer complete.")
            self.svc().setdefault("files", {})[name] = {
                "size": int(src.get("size") or 0), "time": _now_str()}

    def _svc_acl_allow(self, cfg, ip):
        st = cfg.svc if isinstance(getattr(cfg, "svc", None), dict) else {}
        acl_id = (st.get("ftp") or {}).get("acl") or ""
        if not acl_id:
            return True
        rules = (st.get("acls") or {}).get(str(acl_id)) or []
        src = self._svc_local_ip(ip) or ""
        for r in sorted(rules, key=lambda x: int(x.get("id") or 0)):
            if r.get("action") == "permit":
                net = r.get("src") or ""
                wild = r.get("wild") or "0"
                if net and _ip_in(net, wild, src):
                    return True
            elif r.get("action") == "deny":
                return False
        return False

    # ---------- aaa 视图 ----------
    def _svc_aaa(self, cmd, toks, line):
        st = self.svc()
        if cmd in ("quit", "return", "q"):
            self.set_service_mode("")
            return True
        if cmd == "local-user" and len(toks) > 1:
            name = toks[1]
            user = st["users"].setdefault(name, {"password": "",
                                                 "services": [], "priv": 0,
                                                 "ftpdir": "flash:/"})
            rest = [t.lower() for t in toks[2:]]
            if rest and rest[0] in ("password", "irreversible-cipher"):
                if len(toks) > 3:
                    user["password"] = toks[3]
                    self._p(f"Info: The password of user {name} is set.")
                else:
                    self._p("Please configure the login password (8-128)")
                    self.ask = {"kind": "yn", "yes": lambda: None}
                    self._p("Please enter new password:")
                    self.set_service_mode("")
                    self.svc_pending_user = name
                    self.editor.secret = True
                    self._p("")
                    self._p("Error: 交互设置密码请用 "
                            f"'local-user {name} password 密码' 形式。")
                    self.set_service_mode("aaa")
                return True
            if rest and rest[0] == "service-type":
                svc_types = [t for t in rest[1:]]
                user["services"] = svc_types
                self._p("Info: The service type of the local user is set.")
                return True
            if rest and rest[0] == "privilege" and len(rest) > 2:
                user["priv"] = int(rest[2]) if rest[2].isdigit() else 0
                self._p("Info: The privilege level is set.")
                return True
            if rest and rest[0] == "ftp-directory" and len(toks) > 3:
                user["ftpdir"] = toks[3]
                return True
            self._p(f"Info: The user {name} is configured.")
            return True
        if cmd == "quit":
            self.set_service_mode("")
            return True
        self._p("Error: Unrecognized command found at '^' position.")
        return True

    # ---------- vty 视图 ----------
    def _svc_vty(self, cmd, toks, line):
        st = self.svc()["vty"]
        if cmd in ("quit", "return", "q"):
            self.set_service_mode("")
            return True
        if cmd == "authentication-mode" and len(toks) > 1:
            st["auth"] = toks[1].lower()
            return True
        if cmd == "protocol" and len(toks) > 2:
            st["proto"] = toks[2].lower()
            return True
        if cmd == "user" and len(toks) > 2 and toks[1].lower() == "privilege":
            st["priv"] = int(toks[2]) if toks[2].isdigit() else 0
            return True
        self._p("Error: Unrecognized command found at '^' position.")
        return True

    # ---------- acl 视图 ----------
    def _svc_acl(self, cmd, toks, line):
        st = self.svc()
        rules = st["acls"].setdefault(self.svc_acl, [])
        if cmd in ("quit", "return", "q"):
            self.set_service_mode("")
            return True
        if cmd == "rule" and len(toks) > 1:
            rid = toks[1]
            if not rid.isdigit():
                rid = str(len(rules) * 5 + 5)
            rest = [t.lower() for t in toks[2:]]
            entry = {"id": int(rid)}
            if rest and rest[0] in ("permit", "deny"):
                entry["action"] = rest[0]
                if len(rest) > 2 and rest[1] == "source":
                    entry["src"] = toks[4] if len(toks) > 4 else ""
                    entry["wild"] = toks[5] if len(toks) > 5 else "0"
                else:
                    entry["src"] = ""
                rules[:] = [r for r in rules if str(r.get("id")) != rid]
                rules.append(entry)
                self.cfg.save()
            return True
        self._p("Error: Unrecognized command found at '^' position.")
        return True

    # ---------- 显示 ----------
    def _svc_display(self, toks):
        head = toks[0].lower()
        st = self.svc()
        if head == "users":
            self._svc_show_users()
            return True
        if head == "ftp-server" or (head == "ftp" and len(toks) > 1):
            ftp = st["ftp"]
            self._p(f"  FTP server is {'enabled' if ftp['enable'] else 'disabled'}.")
            if ftp.get("acl"):
                self._p(f"  FTP server ACL: {ftp['acl']}")
            return True
        if head == "ssh" and len(toks) > 1:
            ssh = st["ssh"]
            self._p("SSH server status: "
                    f"{'Enabled' if ssh['stelnet'] else 'Disabled'}")
            self._p(f"SSH listening port: {ssh['port']}")
            return True
        if head == "acl" and len(toks) > 1:
            rules = st["acls"].get(str(toks[1])) or []
            self._p(f"Basic ACL {toks[1]}, 1 rule" if rules else
                    f"Basic ACL {toks[1]}")
            for r in sorted(rules, key=lambda x: int(x.get("id") or 0)):
                src = r.get("src") or "any"
                self._p(f"  rule {r.get('id')} {r.get('action')} "
                        f"source {src}")
            return True
        return False

    def _svc_show_users(self):
        st = self.svc()
        self._p("NOTE:")
        self._p("User-Intf: The absolute number and the relative number of "
                "user interface")
        self._p("-----------------------------------------------------------------")
        self._p("  User-Intf      Delay     Type   Network Address  Authen  "
                "Username")
        self._p("-----------------------------------------------------------------")
        self._p("* 0    CON 0    00:00:00    --     1                pass    "
                "Unspecified")
        i = 34
        now = time.time()
        for s in st["sessions"]:
            t = int(max(0, now - (s.get("t0") or now)))
            delay = f"{t // 3600:02d}:{t // 60 % 60:02d}:{t % 60:02d}"
            self._p(f"  {i}   VTY 0    {delay:<10}{s.get('type', 'SSH'):<7}"
                    f"{s.get('addr', '-'):<17}pass    {s.get('user', '')}")
            i += 1
        self._p("-----------------------------------------------------------------")

    # ---------- flash ----------
    def _svc_dir(self):
        files = self.svc()["files"]
        self._p("Directory of flash:/")
        self._p("")
        self._p("  Idx  Attr     Size(Byte)  Date                Time          "
                "  FileName")
        for i, (name, info) in enumerate(sorted(files.items()), 1):
            self._p(f"  {i:<5}-rw-  {info.get('size', 0):>10}  "
                    f"{info.get('time', _now_str())}  {name}")
        self._p("")
        self._p("1,070,832 KB total (326,768 KB free)")

    def _svc_write_file(self, name, text=""):
        st = self.svc()
        if not text:
            try:
                if hasattr(self.cfg, "config_text"):
                    text = self.cfg.config_text(self.if_name)
                elif hasattr(self.cfg, "text"):
                    text = self.cfg.text()
            except Exception:
                text = ""
        size = len(text.encode("utf-8"))
        st["files"][name] = {"size": size, "time": _now_str()}
        self.cfg.save()
        self._p("Now saving the current configuration to the slot 1")
        self._p("Info: Save the configuration successfully.")

    # ---------- 地址 ----------
    def _svc_local_ip(self, remote):
        """本机面向 remote 的地址（挑同一网段的接口 IP）。"""
        cands = []
        for vid, v in (getattr(self.cfg, "vlanifs", None) or {}).items():
            if v.get("ip"):
                cands.append((v["ip"], v.get("mask") or "255.255.255.0"))
        lb = getattr(self.cfg, "loopback", None) or {}
        if lb.get("ip"):
            cands.append((lb["ip"], "255.255.255.255"))
        for ip, mask in cands:
            if _ip_in(ip, _wild(mask), remote):
                return ip
        return cands[0][0] if cands else ""

    # ---------- 配置回显 ----------
    def svc_text(self):
        """给 display current-configuration 用的几段。"""
        st = self.svc()
        lines = []
        vty = st["vty"]
        if vty.get("auth") or vty.get("proto"):
            lines.append("user-interface vty 0 4")
            if vty.get("auth"):
                lines.append(f" authentication-mode {vty['auth']}")
            if vty.get("proto"):
                lines.append(f" protocol inbound {vty['proto']}")
            if vty.get("priv"):
                lines.append(f" user privilege level {vty['priv']}")
            lines.append("#")
        if st["users"]:
            lines.append("aaa")
            for name, u in st["users"].items():
                if u.get("password"):
                    lines.append(f" local-user {name} password "
                                 "irreversible-cipher ******")
                if u.get("services"):
                    lines.append(f" local-user {name} service-type "
                                 f"{' '.join(u['services'])}")
                if u.get("priv"):
                    lines.append(f" local-user {name} privilege level "
                                 f"{u['priv']}")
                if u.get("ftpdir"):
                    lines.append(f" local-user {name} ftp-directory "
                                 f"{u['ftpdir']}")
            lines.append("#")
        ssh = st["ssh"]
        if ssh.get("stelnet"):
            lines.append("stelnet server enable")
        if ssh.get("port") and ssh["port"] != 22:
            lines.append(f"ssh server port {ssh['port']}")
        for name in ssh.get("users") or {}:
            lines.append(f"ssh user {name}")
            lines.append(f"ssh user {name} authentication-type password")
        if ssh.get("client_first"):
            lines.append("ssh client first-time enable")
        ftp = st["ftp"]
        if ftp.get("enable"):
            lines.append("ftp server enable")
            lines.append("ftp server source all-interface")
        if ftp.get("acl"):
            lines.append(f"ftp server acl {ftp['acl']}")
        for acl_id, rules in st["acls"].items():
            if not rules:
                continue
            lines.append(f"acl number {acl_id}")
            for r in sorted(rules, key=lambda x: int(x.get("id") or 0)):
                if r.get("src"):
                    lines.append(f" rule {r['id']} {r['action']} source "
                                 f"{r['src']} {r.get('wild') or '0'}")
                else:
                    lines.append(f" rule {r['id']} {r['action']}")
            lines.append("#")
        return lines


def _wild(mask):
    try:
        parts = [255 - int(x) for x in str(mask).split(".")]
        return ".".join(str(p) for p in parts)
    except ValueError:
        return "0.0.0.0"


def _ip4(text):
    """把 "192.168.1.0" / "0" / "0.0.0.255" 统一成 4 段。"""
    parts = [int(x) for x in str(text or "0").split(".")]
    while len(parts) < 4:
        parts.append(0)
    return parts[:4]


def _ip_in(net, wild, ip):
    try:
        a = _ip4(net)
        w = _ip4(wild)
        b = _ip4(ip)
    except (TypeError, ValueError):
        return False
    if len(b) != 4:
        return False
    for i in range(4):
        if (a[i] & ~w[i]) != (b[i] & ~w[i]):
            return False
    return True
