#!/usr/bin/env python3
"""Ensure Official KernelSU (main) + SuSFS (gki-android16-6.12) source compatibility.

Why this script exists:
  Official tiann/KernelSU `main` evolves rapidly (e.g. init.c, sucompat, ksud_integration,
  selinux_hide, app_profile, sulog, symbol_resolver), while simonpunk/susfs4ksu's
  `10_enable_susfs_for_ksu.patch` can lag behind by a few commits.

  This script normalizes and strictly validates the exact compatibility invariants
  proven on android16-6.12 (GKI 6.12.69):
  - core/init.c: susfs_init(), ksu_sucompat_init(), ksu_setuid_hook_init(), no ksu_late_loaded
  - Kbuild: ensures feature/selinux_hide.o, hook/lsm_hook.o, hook/arm64/patch_memory.o
  - hook/lsm_hook.c: only adds fallback symbol_resolver exports if infra/symbol_resolver.o is absent
  - feature/selinux_hide.c: exports required globals/hooks cleanly for SuSFS 6.12
  - supercall/dispatch.c: ensures <linux/namei.h> & <linux/susfs.h> includes
  - runtime/ksud_integration.c & runtime/boot_event.c: single-arg ksu_handle_sys_read,
    ksu_handle_vfs_fstat, static keys for inline hooks
  - sulog/event.h callers: ensures (struct user_arg_ptr *)argv_user cast when pointer required
  - policy/app_profile.{c,h}: non-static disable_seccomp, int escape_to_root_for_init(void)
  - feature/sucompat.{c,h}: matches common/fs/open.c ksu_handle_faccessat signature
    (`struct filename **` vs `const char __user **`), avoids duplicate get_user_arg_ptr
  - Kconfig: ensures all required CONFIG_KSU_SUSFS* symbols exist
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from textwrap import dedent


INIT_BODY = """int __init kernelsu_init(void)
{
#ifdef CONFIG_KSU_DEBUG
    pr_alert("*************************************************************");
    pr_alert("**     NOTICE NOTICE NOTICE NOTICE NOTICE NOTICE NOTICE    **");
    pr_alert("**                                                         **");
    pr_alert("**         You are running KernelSU in DEBUG mode          **");
    pr_alert("**                                                         **");
    pr_alert("**     NOTICE NOTICE NOTICE NOTICE NOTICE NOTICE NOTICE    **");
    pr_alert("*************************************************************");
#endif

    if (allow_shell) {
        pr_alert("shell is allowed at init!");
    }

    ksu_cred = prepare_creds();
    if (!ksu_cred) {
        pr_err("prepare cred failed!\\n");
    }

#ifdef CONFIG_KSU_SUSFS
    susfs_init();
#endif // #ifdef CONFIG_KSU_SUSFS

    ksu_feature_init();

    ksu_supercalls_init();

    ksu_sucompat_init();

    ksu_setuid_hook_init();

    ksu_sulog_init();

    ksu_adb_root_init();
    ksu_selinux_hide_init();

    ksu_allowlist_init();

    ksu_throne_tracker_init();

    ksu_ksud_init();

    ksu_file_wrapper_init();

    return 0;
}
"""

EXIT_BODY = """void __exit kernelsu_exit(void)
{
    ksu_supercalls_exit();

    // Wait for any in-flight RCU readers (e.g. handler traversing allow_list)
    synchronize_rcu();

    // Now safe to release data structures
    ksu_observer_exit();

    ksu_throne_tracker_exit();

    ksu_allowlist_exit();

    ksu_selinux_hide_exit();
    ksu_adb_root_exit();

    ksu_sulog_exit();

    ksu_feature_exit();

    if (ksu_cred) {
        put_cred(ksu_cred);
    }
}
"""


def replace_function(text: str, signature: str, replacement: str) -> str:
    start = text.find(signature)
    if start == -1:
        raise SystemExit(f"function not found: {signature}")

    brace = text.find("{", start)
    if brace == -1:
        raise SystemExit(f"function body not found: {signature}")

    depth = 0
    end = None
    for index in range(brace, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                end = index + 1
                break

    if end is None:
        raise SystemExit(f"function body is not balanced: {signature}")

    return text[:start] + replacement + text[end:]


def replace_first_function(text: str, signatures: tuple[str, ...], replacement: str) -> str:
    for signature in signatures:
        pattern = re.compile(re.escape(signature) + r"\s*\{")
        match = pattern.search(text)
        if not match:
            continue
        start = match.start()
        brace = match.end() - 1
        depth = 0
        for index in range(brace, len(text)):
            if text[index] == "{":
                depth += 1
            elif text[index] == "}":
                depth -= 1
                if depth == 0:
                    return text[:start] + replacement + text[index + 1 :]
        raise SystemExit(f"function body is not balanced: {signature}")
    raise SystemExit(f"function not found: {' / '.join(signatures)}")


def ensure_line_after(text: str, anchor: str, line: str) -> str:
    if line in text:
        return text
    if anchor not in text:
        raise SystemExit(f"include anchor not found: {anchor.strip()}")
    return text.replace(anchor, anchor + line, 1)


def ensure_line_after_any(text: str, anchors: tuple[str, ...], line: str, error_message: str) -> str:
    if line in text:
        return text
    for anchor in anchors:
        if anchor in text:
            return text.replace(anchor, anchor + line, 1)
    raise SystemExit(error_message)


def ensure_include(text: str, include: str, anchor: str) -> str:
    if include in text:
        return text
    if anchor in text:
        return text.replace(anchor, anchor + include + "\n", 1)
    return include + "\n" + text


def ensure_susfs_kconfig(ksu_dir: Path) -> bool:
    path = ksu_dir / "Kconfig"
    if not path.exists():
        raise SystemExit(f"Kconfig not found: {path}")

    text = path.read_text(encoding="utf-8")
    options = [
        ("KSU_SUSFS", "KernelSU addon - SUSFS", ["KSU", "THREAD_INFO_IN_TASK"]),
        ("KSU_SUSFS_SUS_PATH", "Enable to hide suspicious path", ["KSU_SUSFS"]),
        ("KSU_SUSFS_SUS_MOUNT", "Enable to hide suspicious mounts", ["KSU_SUSFS"]),
        ("KSU_SUSFS_SUS_KSTAT", "Enable to spoof suspicious kstat", ["KSU_SUSFS"]),
        ("KSU_SUSFS_SPOOF_UNAME", "Enable to spoof uname", ["KSU_SUSFS"]),
        ("KSU_SUSFS_ENABLE_LOG", "Enable logging susfs log to kernel", ["KSU_SUSFS"]),
        ("KSU_SUSFS_HIDE_KSU_SUSFS_SYMBOLS", "Enable to hide ksu and susfs symbols", ["KSU_SUSFS"]),
        ("KSU_SUSFS_SPOOF_CMDLINE_OR_BOOTCONFIG", "Enable to spoof cmdline or bootconfig", ["KSU_SUSFS"]),
        ("KSU_SUSFS_OPEN_REDIRECT", "Enable to redirect opened paths", ["KSU_SUSFS"]),
        ("KSU_SUSFS_SUS_MAP", "Enable to hide suspicious maps", ["KSU_SUSFS"]),
    ]

    defined = set(re.findall(r"(?m)^[ \t]*(?:menuconfig|config)[ \t]+([A-Za-z0-9_]+)\b", text))
    missing = [opt for opt in options if opt[0] not in defined]
    if not missing:
        print(f"[OK] {path} already defines all base SUSFS Kconfig symbols")
        return False

    lines = ["", 'menu "KernelSU - SUSFS (compatibility)"']
    for name, prompt, deps in missing:
        lines.extend([f"config {name}", f'  bool "{prompt}"'])
        lines.extend(f"  depends on {dep}" for dep in deps)
        lines.extend(["  default y", ""])
    lines.append("endmenu")
    block = "\n".join(lines)

    marker = "\nendmenu\n"
    if marker in text:
        text = text.rsplit(marker, 1)[0].rstrip() + "\n" + block + marker
    else:
        text = text.rstrip() + "\n" + block + "\n"
    path.write_text(text, encoding="utf-8")
    print(f"[PATCH] Injected missing SUSFS Kconfig symbols into {path}: {', '.join(o[0] for o in missing)}")
    return True


def ensure_official_runtime_compat(ksu_dir: Path) -> bool:
    path = ksu_dir / "runtime/ksud_integration.c"
    if not path.exists():
        return False

    text = path.read_text(encoding="utf-8")
    original = text

    text = re.sub(
        r"(?m)^(?:static\s+)?void\s+ksu_handle_sys_read\s*\(\s*unsigned int fd\s*,\s*char __user \*\*buf_ptr\s*,\s*size_t \*count_ptr\s*\)",
        "void ksu_handle_sys_read(unsigned int fd)",
        text,
        count=1,
    )
    text = re.sub(
        r"(?m)^static void\s+ksu_handle_sys_read\s*\(\s*unsigned int fd\s*\)",
        "void ksu_handle_sys_read(unsigned int fd)",
        text,
        count=1,
    )
    text = text.replace("ksu_handle_sys_read(fd, buf_ptr, count_ptr);", "ksu_handle_sys_read(fd);")
    text = ensure_include(text, "#include <linux/static_key.h>", "#include <linux/printk.h>\n")
    if "register_kprobe(" in text or "unregister_kprobe(" in text or "struct kprobe" in text:
        text = ensure_include(text, "#include <linux/kprobes.h>", "#include <linux/input-event-codes.h>\n")

    if "DEFINE_STATIC_KEY_TRUE(ksu_is_init_rc_hook_enabled);" not in text:
        block = dedent(
            """\

            #ifdef CONFIG_KSU_SUSFS
            DEFINE_STATIC_KEY_TRUE(ksu_is_init_rc_hook_enabled);
            DEFINE_STATIC_KEY_TRUE(ksu_is_input_hook_enabled);
            #endif
            """
        )
        anchor = '#include "hook/syscall_event_bridge.h"\n'
        if anchor not in text:
            raise SystemExit(f"{path} missing syscall_event_bridge.h include anchor")
        text = text.replace(anchor, anchor + block, 1)

    decls = []
    if not re.search(r"(?m)^static void stop_init_rc_hook\s*\(\s*(?:void)?\s*\)\s*;", text):
        decls.append("static void stop_init_rc_hook(void);")
    if not re.search(r"(?m)^void ksu_stop_input_hook_runtime\s*\(\s*(?:void)?\s*\)\s*;", text):
        decls.append("void ksu_stop_input_hook_runtime(void);")
    if "stop_input_hook_work" in text and not re.search(
        r"(?m)^static struct work_struct stop_input_hook_work\s*;", text
    ):
        decls.append("static struct work_struct stop_input_hook_work;")
    if decls:
        block = "\n/* Official SUSFS runtime compatibility declarations. */\n" + "\n".join(decls) + "\n"
        text = ensure_line_after_any(
            text,
            ("// clang-format on\n", '#include "hook/syscall_event_bridge.h"\n'),
            block,
            f"{path} missing runtime declaration anchor",
        )

    if (
        not re.search(r"(?m)^void\s+ksu_handle_vfs_fstat\s*\(", text)
        or "orig_sys_fstat(" in text
        or "statbuf" in text
    ):
        load_module = "        load_module_rc_once();\n" if "load_module_rc_once(" in text else ""
        extra_expr = "ksu_rc_len + module_rc_len" if "module_rc_len" in text else "ksu_rc_len"
        log_args = (
            ", orig_size, *kstat_size_ptr, ksu_rc_len, module_rc_len"
            if "module_rc_len" in text
            else ", orig_size, *kstat_size_ptr, ksu_rc_len"
        )
        log_fmt = (
            "adding rc len: %lld -> %lld (static=%zu module=%zu)"
            if "module_rc_len" in text
            else "adding rc len: %lld -> %lld (static=%zu)"
        )
        block = (
            "void ksu_handle_vfs_fstat(int fd, loff_t *kstat_size_ptr)\n"
            "{\n"
            "    loff_t orig_size;\n"
            "    size_t extra;\n"
            "    struct file *file;\n\n"
            "    if (!kstat_size_ptr)\n"
            "        return;\n\n"
            "    file = fget(fd);\n"
            "    if (!file)\n"
            "        return;\n\n"
            "    if (is_init_rc(file)) {\n"
            "        orig_size = *kstat_size_ptr;\n"
            f"{load_module}"
            f"        extra = {extra_expr};\n"
            "        *kstat_size_ptr = orig_size + extra;\n"
            f'        pr_info("{log_fmt}"{log_args});\n'
            "    }\n"
            "    fput(file);\n"
            "}\n\n"
        )
        replaced = False
        for sig in (
            "void ksu_handle_vfs_fstat(int fd, loff_t *kstat_size_ptr)",
            "static long ksu_sys_fstat(const struct pt_regs *regs)",
        ):
            if re.search(re.escape(sig) + r"\s*\{", text):
                text = replace_first_function(text, (sig,), block)
                replaced = True
                break
        if not replaced:
            for anchor in (
                "\nstatic long (*orig_sys_read)(const struct pt_regs *regs);",
                "\nstatic unsigned int volumedown_pressed_count",
            ):
                if anchor in text:
                    text = text.replace(anchor, "\n" + block + anchor.lstrip("\n"), 1)
                    replaced = True
                    break
        if not replaced:
            raise SystemExit(f"{path} missing ksu_handle_vfs_fstat insertion anchor")

    if "ksu init rc inline hook disabled" not in text and "ksu_syscall_table_unhook(" in text:
        text = replace_first_function(
            text,
            ("static void stop_init_rc_hook()", "static void stop_init_rc_hook(void)"),
            dedent(
                """\
                static void stop_init_rc_hook(void)
                {
                #ifdef CONFIG_KSU_SUSFS
                    if (static_key_enabled(&ksu_is_init_rc_hook_enabled)) {
                        static_branch_disable(&ksu_is_init_rc_hook_enabled);
                        pr_info("ksu init rc inline hook disabled\\n");
                    }
                #else
                    ksu_syscall_table_unhook(__NR_read);
                    ksu_syscall_table_unhook(__NR_fstat);
                    pr_info("unregister init_rc syscall hook\\n");
                #endif
                }
                """
            ),
        )

    if (
        "ksu input inline hook disabled" not in text
        and re.search(r"(?m)^void\s+ksu_stop_input_hook_runtime\s*\([^;{]*\)\s*\{", text)
    ):
        text = replace_first_function(
            text,
            ("void ksu_stop_input_hook_runtime(void)", "void ksu_stop_input_hook_runtime()"),
            dedent(
                """\
                void ksu_stop_input_hook_runtime(void)
                {
                    static bool input_hook_stopped = false;
                    bool ret;

                    if (input_hook_stopped) {
                        return;
                    }
                    input_hook_stopped = true;
                #ifdef CONFIG_KSU_SUSFS
                    if (static_key_enabled(&ksu_is_input_hook_enabled)) {
                        static_branch_disable(&ksu_is_input_hook_enabled);
                        pr_info("ksu input inline hook disabled\\n");
                    }
                #endif
                    ret = schedule_work(&stop_input_hook_work);
                    pr_info("unregister input kprobe: %d!\\n", ret);
                }
                """
            ),
        )

    if "ksud: using SUSFS inline init.rc hooks" not in text and "ksu_syscall_table_hook(" in text:
        text = replace_first_function(
            text,
            ("void __init ksu_ksud_init()", "void __init ksu_ksud_init(void)"),
            dedent(
                """\
                void __init ksu_ksud_init(void)
                {
                    int ret;

                #ifndef CONFIG_KSU_SUSFS
                    ksu_syscall_table_hook(__NR_read, ksu_sys_read, &orig_sys_read);
                    ksu_syscall_table_hook(__NR_fstat, ksu_sys_fstat, &orig_sys_fstat);
                #else
                    pr_info("ksud: using SUSFS inline init.rc hooks\\n");
                #endif

                    ret = register_kprobe(&input_event_kp);
                    pr_info("ksud: input_event_kp: %d\\n", ret);

                    INIT_WORK(&stop_input_hook_work, do_stop_input_hook);
                }
                """
            ),
        )

    if "ksu_handle_execveat_ksud(path, &argv);" in text:
        text = replace_first_function(
            text,
            ("void ksu_execve_hook_ksud(const struct pt_regs *regs)",),
            dedent(
                """\
                void ksu_execve_hook_ksud(const struct pt_regs *regs)
                {
                #ifdef CONFIG_KSU_SUSFS
                    /* Official SUSFS uses inline execve hooks instead. */
                    (void)regs;
                #else
                    const char __user **filename_user = (const char **)&PT_REGS_PARM1(regs);
                    const char __user *const __user *__argv = (const char __user *const __user *)PT_REGS_PARM2(regs);
                    struct user_arg_ptr argv = { .ptr.native = __argv };
                    char path[32];
                    long ret;
                    unsigned long addr;
                    const char __user *fn;

                    if (!filename_user)
                        return;

                    addr = untagged_addr((unsigned long)*filename_user);
                    fn = (const char __user *)addr;

                    memset(path, 0, sizeof(path));
                    ret = strncpy_from_user(path, fn, 32);
                    if (ret < 0) {
                        pr_err("Access filename failed for execve_handler_pre\\n");
                        return;
                    }

                    ksu_handle_execveat_ksud(path, &argv);
                #endif
                }
                """
            ),
        )

    if text == original:
        return False

    path.write_text(text, encoding="utf-8")
    print(f"[PATCH] Updated {path} for Official SUSFS runtime compatibility")
    return True


def ensure_official_boot_event_compat(ksu_dir: Path) -> bool:
    path = ksu_dir / "runtime/boot_event.c"
    if not path.exists():
        return False

    text = path.read_text(encoding="utf-8")
    if "void ksu_stop_input_hook_runtime(void);" in text:
        return False

    updated = ensure_line_after(
        text,
        '#include "runtime/ksud.h"\n',
        "void ksu_stop_input_hook_runtime(void);\n",
    )
    path.write_text(updated, encoding="utf-8")
    print(f"[PATCH] Added ksu_stop_input_hook_runtime declaration to {path}")
    return True


def official_sulog_argv_is_pointer(event_text: str, symbol: str) -> bool:
    pattern = re.compile(
        rf"{re.escape(symbol)}\s*\([^;]*?\bstruct\s+user_arg_ptr\s*\*\s*argv_user\b",
        re.S,
    )
    return pattern.search(event_text) is not None


def ensure_official_sulog_argv_compat(ksu_dir: Path) -> bool:
    event_h = ksu_dir / "sulog/event.h"
    if not event_h.exists():
        return False

    event_text = event_h.read_text(encoding="utf-8")

    def patch_call_second_arg(path: Path, symbol: str) -> bool:
        if not path.exists():
            raise SystemExit(f"Missing {path} while checking {symbol}")
        text = path.read_text(encoding="utf-8")
        match = re.search(rf"{re.escape(symbol)}\s*\(\s*[^,\n]+,\s*([^,\n]+)\s*,", text)
        if not match:
            return False
        current_arg = match.group(1).strip()
        if current_arg in ("(struct user_arg_ptr *)argv_user", "(struct user_arg_ptr*)argv_user", "&argv"):
            return False
        if current_arg != "argv_user":
            raise SystemExit(f"{path}: unexpected 2nd argument for {symbol}: {current_arg}")
        updated = text[: match.start(1)] + "(struct user_arg_ptr *)argv_user" + text[match.end(1) :]
        path.write_text(updated, encoding="utf-8")
        print(f"[PATCH] Fixed {symbol} argv_user pointer cast in {path}")
        return True

    changed = False
    if official_sulog_argv_is_pointer(event_text, "ksu_sulog_capture_sucompat"):
        changed = patch_call_second_arg(ksu_dir / "feature/sucompat.c", "ksu_sulog_capture_sucompat") or changed
    if official_sulog_argv_is_pointer(event_text, "ksu_sulog_capture_root_execve"):
        changed = patch_call_second_arg(ksu_dir / "hook/syscall_event_bridge.c", "ksu_sulog_capture_root_execve") or changed
    return changed


def ensure_official_app_profile_compat(ksu_dir: Path) -> bool:
    changed = False

    header = ksu_dir / "policy/app_profile.h"
    if header.exists():
        header_text = header.read_text(encoding="utf-8")
        updated_header = re.sub(
            r"(?m)^void\s+escape_to_root_for_init\s*\(\s*void\s*\)\s*;",
            "int escape_to_root_for_init(void);",
            header_text,
        )
        if updated_header != header_text:
            header.write_text(updated_header, encoding="utf-8")
            changed = True
            print(f"[PATCH] Updated escape_to_root_for_init prototype in {header}")

    path = ksu_dir / "policy/app_profile.c"
    if not path.exists():
        return changed

    text = path.read_text(encoding="utf-8")
    original = text

    text = text.replace('#include "hook/tp_marker.h"\n', "")
    text = re.sub(r"(?m)^static\s+void\s+disable_seccomp\s*\(\s*void\s*\)", "void disable_seccomp(void)", text, count=1)
    text = re.sub(
        r"(?m)^([ \t]*)disable_seccomp\(\);\n",
        r"\1if (likely(test_thread_flag(TIF_SECCOMP)))\n\1    disable_seccomp();\n",
        text,
        count=1,
    )
    text = re.sub(
        r"(?ms)\n[ \t]*for_each_thread\s*\(\s*p\s*,\s*t\s*\)\s*\{\n"
        r"[ \t]*ksu_set_task_tracepoint_flag\s*\(\s*t\s*\)\s*;\n"
        r"[ \t]*\}\n",
        "\n",
        text,
        count=1,
    )
    if "for_each_thread" not in text:
        text = re.sub(r"(?m)^[ \t]*struct\s+task_struct\s+\*p\s*=\s*current\s*;\n", "", text, count=1)
        text = re.sub(r"(?m)^[ \t]*struct\s+task_struct\s+\*t\s*;\n", "", text, count=1)
    text = re.sub(
        r"(?m)^void\s+escape_to_root_for_init\s*\(\s*void\s*\)",
        "int escape_to_root_for_init(void)",
        text,
        count=1,
    )
    if "int escape_to_root_for_init(void)" in text:
        text = re.sub(
            r'(?m)^([ \t]*)pr_err\("Failed to prepare init\'s creds!\\n"\);\n([ \t]*)return;\n',
            r'\1pr_err("Failed to prepare init\'s creds!\\n");\n\1return -EINVAL;\n',
            text,
            count=1,
        )
        if re.search(r"(?ms)int\s+escape_to_root_for_init\s*\(\s*void\s*\)\s*\{.*?commit_creds\(cred\);\n\s*\}", text):
            text = re.sub(
                r"(?ms)(int\s+escape_to_root_for_init\s*\(\s*void\s*\)\s*\{.*?commit_creds\(cred\);\n)(\s*\})",
                r"\1\n    return 0;\n\2",
                text,
                count=1,
            )

    if text != original:
        path.write_text(text, encoding="utf-8")
        changed = True
        print(f"[PATCH] Updated {path} for Official app_profile compatibility")

    return changed


def ensure_official_sucompat_execveat_compat(kernel_root: Path, ksu_dir: Path) -> bool:
    changed = False
    open_c = kernel_root / "common/fs/open.c"
    faccessat_uses_filename = open_c.exists() and (
        "ksu_handle_faccessat(int *dfd, struct filename **filename" in open_c.read_text(encoding="utf-8")
    )
    faccessat_decl = (
        "int ksu_handle_faccessat(int *dfd, struct filename **filename, int *mode, int *__unused_flags);"
        if faccessat_uses_filename
        else "int ksu_handle_faccessat(int *dfd, const char __user **filename_user, int *mode, int *__unused_flags);"
    )

    header = ksu_dir / "feature/sucompat.h"
    desired_header = dedent(
        """\
        #ifndef __KSU_H_SUCOMPAT
        #define __KSU_H_SUCOMPAT
        #include <asm/ptrace.h>
        #include <linux/types.h>

        struct filename;
        struct user_arg_ptr;
        struct static_key_true;

        extern struct static_key_true ksu_su_compat_enabled;

        void ksu_sucompat_init(void);
        void ksu_sucompat_exit(void);

        // Handler functions exported for hook_manager / SUSFS execveat path
        __FACCESSAT_DECL__
        #if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 1, 0) && defined(CONFIG_KSU_SUSFS)
        int ksu_handle_stat(int *dfd, struct filename **filename, int *flags);
        #else
        int ksu_handle_stat(int *dfd, const char __user **filename_user, int *flags);
        #endif
        int ksu_handle_execveat_init(struct filename *filename, struct user_arg_ptr *argv_user, struct user_arg_ptr *envp_user);
        int ksu_handle_execveat_sucompat(int *fd, struct filename **filename_ptr, void *argv_user,
                                         void *envp_user, int *__never_use_flags);
        int ksu_handle_execveat(int *fd, struct filename **filename_ptr, void *argv,
                                void *envp, int *flags);
        int ksu_handle_post_execveat_sucompat(int *fd, struct filename **filename_ptr,
                                               void *argv_user, void *envp_user,
                                               int *flags, int *retval);
        long ksu_handle_execve_sucompat(const char __user **filename_user, int orig_nr, const struct pt_regs *regs);

        #endif
        """
    ).replace("__FACCESSAT_DECL__", faccessat_decl)
    if header.exists() and header.read_text(encoding="utf-8") != desired_header:
        header.write_text(desired_header, encoding="utf-8")
        changed = True
        print(f"[PATCH] Rewrote {header} (faccessat_uses_filename={faccessat_uses_filename})")

    path = ksu_dir / "feature/sucompat.c"
    if not path.exists():
        return changed

    text = path.read_text(encoding="utf-8")
    original = text

    text = ensure_include(text, "#include <linux/jump_label.h>", "#include <linux/printk.h>\n")
    text = ensure_include(text, "#include <linux/susfs_def.h>", "#include <linux/ptrace.h>\n")
    text = ensure_include(text, "#include <linux/namei.h>", "#include <linux/susfs_def.h>\n")
    text = ensure_include(text, "#include <linux/minmax.h>", "#include <linux/namei.h>\n")
    text = ensure_include(text, "#include <linux/fs_struct.h>", "#include <linux/minmax.h>\n")
    text = ensure_include(text, '#include "selinux/selinux.h"', "#include <linux/fs_struct.h>\n")
    text = ensure_include(text, '#include "objsec.h"', '#include "selinux/selinux.h"\n')
    text = ensure_include(text, '#include "feature/adb_root.h"', '#include "feature/sucompat.h"\n')
    text = ensure_include(text, '#include "uapi/sulog.h"', '#include "sulog/event.h"\n')
    text = ensure_include(text, '#include "supercall/supercall.h"', '#include "feature/adb_root.h"\n')
    text = text.replace('#include "ksu.h"\n', "")
    text = text.replace('#include "util.h"\n', "")

    faccessat_impl = (
        dedent(
            """\
            int ksu_handle_faccessat(int *dfd, struct filename **filename, int *mode,
                                     int *__unused_flags)
            {
                if (unlikely(IS_ERR(*filename) || (*filename)->name == NULL))
                    return 0;

                if (likely(memcmp((*filename)->name, su_path, sizeof(su_path))))
                    return 0;

                if (current_chrooted()) {
                    pr_err("ksu_handle_faccessat: su found but NOT allowed! Because current process is running in chrooted environment\\n");
                    return 0;
                }
                pr_info("ksu_handle_faccessat: su->sh!\\n");
                memcpy((void *)((*filename)->name), sh_path, sizeof(sh_path));
                return 0;
            }"""
        ).strip()
        if faccessat_uses_filename
        else dedent(
            """\
            int ksu_handle_faccessat(int *dfd, const char __user **filename_user, int *mode,
                                     int *__unused_flags)
            {
                char path[sizeof(su_path) + 1] = {0};

                strncpy_from_user(path, *filename_user, sizeof(path));

                if (unlikely(!memcmp(path, su_path, sizeof(su_path)))) {
                    if (current_chrooted()) {
                        pr_err("ksu_handle_faccessat: su found but NOT allowed! Because current process is running in chrooted environment\\n");
                        return 0;
                    }
                    pr_info("ksu_handle_faccessat: su->sh!\\n");
                    *filename_user = sh_user_path();
                }

                return 0;
            }"""
        ).strip()
    )

    replacement = dedent(
        """\
        #define SU_PATH "/system/bin/su"
        #define SH_PATH "/system/bin/sh"

        static const char sh_path[] = SH_PATH;
        static const char su_path[] = SU_PATH;
        static const char ksud_path[] = KSUD_PATH;

        DEFINE_STATIC_KEY_TRUE(ksu_su_compat_enabled);

        static int su_compat_feature_get(u64 *value)
        {
            if (static_key_enabled(&ksu_su_compat_enabled))
                *value = 1;
            else
                *value = 0;
            return 0;
        }

        static int su_compat_feature_set(u64 value)
        {
            bool enable = value != 0;
            if (enable)
                static_branch_enable(&ksu_su_compat_enabled);
            else
                static_branch_disable(&ksu_su_compat_enabled);
            pr_info("su_compat: set to %d\\n", enable);
            return 0;
        }

        static const struct ksu_feature_handler su_compat_handler = {
            .feature_id = KSU_FEATURE_SU_COMPAT,
            .name = "su_compat",
            .get_handler = su_compat_feature_get,
            .set_handler = su_compat_feature_set,
        };

        static __maybe_unused void __user *userspace_stack_buffer(const void *d, size_t len)
        {
            char __user *p = (void __user *)current_user_stack_pointer() - len;

            return copy_to_user(p, d, len) ? NULL : p;
        }

        static __maybe_unused char __user *sh_user_path(void)
        {
            static const char sh_path_local[] = "/system/bin/sh";

            return userspace_stack_buffer(sh_path_local, sizeof(sh_path_local));
        }

        static __maybe_unused char __user *ksud_user_path(void)
        {
            static const char ksud_path_local[] = KSUD_PATH;

            return userspace_stack_buffer(ksud_path_local, sizeof(ksud_path_local));
        }

        static const char __user *get_user_arg_ptr(struct user_arg_ptr argv, int nr)
        {
            const char __user *native;

        #ifdef CONFIG_COMPAT
            if (unlikely(argv.is_compat)) {
                compat_uptr_t compat;

                if (get_user(compat, argv.ptr.compat + nr))
                    return ERR_PTR(-EFAULT);

                return compat_ptr(compat);
            }
        #endif

            if (get_user(native, argv.ptr.native + nr))
                return ERR_PTR(-EFAULT);

            return native;
        }

        /*
         * return 0 -> No further checks should be required afterwards
         * return non-zero -> Further checks should be continued afterwards
         */
        int ksu_handle_execveat_init(struct filename *filename, struct user_arg_ptr *argv_user, struct user_arg_ptr *envp_user)
        {
            if (current->pid != 1 && is_init(get_current_cred())) {
                int ret;
                if (unlikely(strcmp(filename->name, KSUD_PATH) == 0)) {
                    const char __user *argv_user_ptr = get_user_arg_ptr(*argv_user, 0);
                    struct ksu_sulog_pending_event *pending_sucompat = NULL;

                    if (!argv_user_ptr || IS_ERR(argv_user_ptr)) {
                        pr_err("!argv_user_ptr || IS_ERR(argv_user_ptr)\\n");
                        return -EFAULT;
                    }
                    pr_info("hook_manager: escape to root for init executing ksud: %d\\n", current->pid);
                    pending_sucompat = ksu_sulog_capture_sucompat(filename->name, (struct user_arg_ptr *)argv_user, GFP_KERNEL);
                    ret = escape_to_root_for_init();
                    ksu_sulog_emit_pending(pending_sucompat, ret, GFP_KERNEL);
                    if (ret) {
                        pr_err("escape_to_root_for_init() failed: %d\\n", ret);
                    }
                    return ret;
                } else if (likely(strstr(filename->name, "/app_process") == NULL &&
                                   strstr(filename->name, "/adbd") == NULL) &&
                           !susfs_is_current_proc_umounted()) {
                    pr_info("susfs: mark no sucompat checks for pid: '%d', exec: '%s'\\n", current->pid, filename->name);
                    susfs_set_current_proc_umounted();
                    return 0;
                }

        #ifdef CONFIG_COMPAT
                if (unlikely(envp_user->is_compat))
                    ret = 0;
                else
                    ret = 0;
        #else
                ret = 0;
        #endif

                if (ret) {
                    pr_err("adb root failed: %d\\n", ret);
                    return ret;
                }
            }

            return -EINVAL;
        }

        int ksu_handle_execveat_sucompat(int *fd, struct filename **filename_ptr,
                                         void *argv_user, void *envp_user,
                                         int *__never_use_flags)
        {
            struct filename *filename;
            const char __user *argv_user_ptr;
            struct ksu_sulog_pending_event *pending_sucompat = NULL;
            int ret;

            if (unlikely(!filename_ptr || !*filename_ptr || !argv_user || !envp_user))
                return 1;

            filename = *filename_ptr;
            if (IS_ERR(filename) || !filename->name)
                return 1;

            /* Zero means a successful su session to the SUSFS caller. */
            if (!ksu_handle_execveat_init(filename, (struct user_arg_ptr *)argv_user, (struct user_arg_ptr *)envp_user))
                return strcmp(filename->name, KSUD_PATH) ? 1 : 0;

            if (likely(memcmp(filename->name, su_path, sizeof(su_path))))
                return 1;

            if (current_chrooted()) {
                pr_err("ksu_handle_execveat_sucompat: su found but NOT allowed! Because current process is running in chrooted environment\\n");
                return 1;
            }

            argv_user_ptr = get_user_arg_ptr(*((struct user_arg_ptr *)argv_user), 0);
            if (!argv_user_ptr || IS_ERR(argv_user_ptr)) {
                pr_err("!argv_user_ptr || IS_ERR(argv_user_ptr)\\n");
                return -EFAULT;
            }

            pr_info("ksu_handle_execveat_sucompat: su found\\n");

            memcpy((void *)filename->name, ksud_path, sizeof(ksud_path));

            pending_sucompat = ksu_sulog_capture_sucompat(filename->name, (struct user_arg_ptr *)argv_user, GFP_KERNEL);

            ret = escape_with_root_profile();
            if (ret)
                pr_err("escape_with_root_profile() failed: %d\\n", ret);

            ksu_sulog_emit_pending(pending_sucompat, ret, GFP_KERNEL);
            return ret;
        }

        #ifdef CONFIG_KSU_SUSFS
        int ksu_handle_post_execveat_sucompat(int *fd, struct filename **filename_ptr,
                                               void *argv_user, void *envp_user,
                                               int *flags, int *retval)
        {
            /* Never inject a driver FD into an ordinary or failed exec. */
            if (!retval || *retval < 0 || !filename_ptr || !*filename_ptr ||
                IS_ERR(*filename_ptr) || !(*filename_ptr)->name ||
                strcmp((*filename_ptr)->name, KSUD_PATH))
                return 0;
            (void)ksu_install_su_fd();
            return 0;
        }
        #endif

        int ksu_handle_execveat(int *fd, struct filename **filename_ptr, void *argv,
                                void *envp, int *flags)
        {
            if (ksu_handle_execveat_ksud(fd, filename_ptr, argv, envp, flags))
                return 1;

            return ksu_handle_execveat_sucompat(fd, filename_ptr, argv, envp, flags);
        }

        __FACCESSAT_IMPL__

        #if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 1, 0)
        int ksu_handle_stat(int *dfd, struct filename **filename, int *flags)
        {
            if (unlikely(IS_ERR(*filename) || (*filename)->name == NULL))
                return 0;

            if (likely(memcmp((*filename)->name, su_path, sizeof(su_path))))
                return 0;

            if (current_chrooted()) {
                pr_err("ksu_handle_stat: su found but NOT allowed! Because current process is running in chrooted environment\\n");
                return 0;
            }
            pr_info("ksu_handle_stat: su->sh!\\n");
            memcpy((void *)((*filename)->name), sh_path, sizeof(sh_path));
            return 0;
        }
        #else
        int ksu_handle_stat(int *dfd, const char __user **filename_user, int *flags)
        {
            char path[sizeof(su_path) + 1] = {0};

            if (unlikely(!filename_user))
                return 0;

            strncpy_from_user(path, *filename_user, sizeof(path));

            if (unlikely(!memcmp(path, su_path, sizeof(su_path)))) {
                if (current_chrooted()) {
                    pr_err("ksu_handle_stat: su found but NOT allowed! Because current process is running in chrooted environment\\n");
                    return 0;
                }
                pr_info("ksu_handle_stat: su->sh!\\n");
                *filename_user = sh_user_path();
            }

            return 0;
        }
        #endif // #if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 1, 0)

        long ksu_handle_execve_sucompat(const char __user **filename_user, int orig_nr, const struct pt_regs *regs)
        {
            /* Official SUSFS routes execveat through fs/exec.c direct hooks instead. */
            (void)filename_user;
            (void)orig_nr;
            (void)regs;
            return -EINVAL;
        }

        // sucompat: permitted process can execute 'su' to gain root access.
        """
    ).replace("__FACCESSAT_IMPL__", faccessat_impl)

    # If runtime/ksud.h already defines static inline get_user_arg_ptr, drop duplicate here
    ksud_header = ksu_dir / "runtime/ksud.h"
    if ksud_header.exists() and "static inline const char __user *get_user_arg_ptr" in ksud_header.read_text(
        encoding="utf-8"
    ):
        stripped = re.sub(
            r"static const char __user \*get_user_arg_ptr\(struct user_arg_ptr argv, int nr\)\n\{.*?\n\}\n\n",
            "",
            replacement,
            count=1,
            flags=re.S,
        )
        if stripped == replacement:
            raise SystemExit(f"{path}: runtime/ksud.h defines get_user_arg_ptr, failed to strip duplicate")
        replacement = stripped
        print(f"[INFO] runtime/ksud.h provides get_user_arg_ptr; omitted duplicate in {path}")

    region_pattern = re.compile(
        r'#define SU_PATH "/system/bin/su"\n#define SH_PATH "/system/bin/sh"\n.*?\n// sucompat: permitted process can execute \'su\' to gain root access\.\n',
        re.S,
    )
    if not region_pattern.search(text):
        raise SystemExit(f"{path} missing Official sucompat execveat replacement anchor")
    text = region_pattern.sub(lambda _match: replacement, text, count=1)

    if text != original:
        path.write_text(text, encoding="utf-8")
        changed = True
        print(f"[PATCH] Updated {path} for Official sucompat execveat compatibility")

    return changed


def normalize_official_selinux_hide_exports(text: str) -> str:
    subs = [
        (r"(?m)^\s*(?:static\s+|__maybe_static\s+)*struct\s+selinux_state\s+fake_state\s*;", "struct selinux_state fake_state;"),
        (r"(?m)^\s*(?:static\s+|__maybe_static\s+)*bool\s+ksu_selinux_hide_running\s+__read_mostly\s*=\s*false\s*;", "bool ksu_selinux_hide_running __read_mostly = false;"),
        (r"(?m)^\s*(?:static\s+|__maybe_static\s+)*bool\s+ksu_selinux_hide_enabled\s+__read_mostly\s*=\s*false\s*;", "bool ksu_selinux_hide_enabled __read_mostly = false;"),
        (r"(?m)^\s*(?:static\s+|__maybe_static\s+)*int\s+security_context_to_sid_with_policy\s*\(", "int security_context_to_sid_with_policy("),
        (r"(?m)^\s*(?:static\s+|__maybe_static\s+)*int\s+security_sid_to_context_with_policy\s*\(", "int security_sid_to_context_with_policy("),
        (r"(?m)^\s*(?:static\s+|__maybe_static\s+)*void\s+__nocfi\s+security_compute_av_user_with_policy\s*\(", "void __nocfi security_compute_av_user_with_policy("),
        (r"(?m)^\s*(?:static\s+|__maybe_static\s+)*void\s+security_compute_av_user_with_policy\s*\(", "void security_compute_av_user_with_policy("),
        (r"(?m)^\s*(?:static\s+|__maybe_static\s+)*DEFINE_STATIC_KEY_FALSE\s*\(\s*fake_status_initialize_key\s*\)\s*;", "DEFINE_STATIC_KEY_FALSE(fake_status_initialize_key);"),
        (r"(?m)^\s*(?:static\s+|__maybe_static\s+)*struct\s+page\s*\*\s*fake_status\s*(?:=\s*NULL)?\s*;", "struct page *fake_status = NULL;"),
        (r"(?m)^\s*(?:static\s+|__maybe_static\s+)*void\s+initialize_fake_status\s*\(\s*(?:void)?\s*\)", "void initialize_fake_status(void)"),
    ]
    for pattern, repl in subs:
        text = re.sub(pattern, repl, text)
    return text


def ensure_official_selinux_hide_exports(text: str, path: Path) -> str:
    text = normalize_official_selinux_hide_exports(text)

    if not re.search(r"(?m)^\s*bool\s+ksu_selinux_hide_enabled\s+__read_mostly\s*=\s*false\s*;", text):
        text = ensure_line_after_any(
            text,
            ("static DEFINE_MUTEX(selinux_hide_mutex);\n", "DEFINE_MUTEX(selinux_hide_mutex);\n"),
            "bool ksu_selinux_hide_enabled __read_mostly = false;\n",
            f"{path} missing selinux_hide_mutex anchor",
        )
    if not re.search(r"(?m)^\s*bool\s+ksu_selinux_hide_running\s+__read_mostly\s*=\s*false\s*;", text):
        text = ensure_line_after_any(
            text,
            ("bool ksu_selinux_hide_enabled __read_mostly = false;\n",),
            "bool ksu_selinux_hide_running __read_mostly = false;\n",
            f"{path} missing ksu_selinux_hide_enabled anchor",
        )
    if not re.search(r"(?m)^\s*struct\s+selinux_state\s+fake_state\s*;", text):
        text = ensure_line_after_any(
            text,
            ("bool ksu_selinux_hide_running __read_mostly = false;\n",),
            "struct selinux_state fake_state;\n",
            f"{path} missing ksu_selinux_hide_running anchor",
        )

    additions = []
    if not re.search(r"(?m)^\s*DEFINE_STATIC_KEY_FALSE\s*\(\s*fake_status_initialize_key\s*\)\s*;", text):
        additions.append("DEFINE_STATIC_KEY_FALSE(fake_status_initialize_key);")
    if not re.search(r"(?m)^\s*struct\s+page\s*\*\s*fake_status\s*=\s*NULL\s*;", text):
        additions.append("struct page *fake_status = NULL;")
    if not re.search(r"(?m)^\s*void\s+initialize_fake_status\s*\(\s*(?:void)?\s*\)\s*\{", text):
        additions.extend(["void initialize_fake_status(void)", "{", "}"])
    if additions:
        if "#include <linux/jump_label.h>" not in text:
            text = ensure_include(text, "#include <linux/jump_label.h>", "#include <linux/mutex.h>\n")
        block = "\n".join(["", "#ifdef CONFIG_KSU_SUSFS", *additions, "#endif", ""])
        text = ensure_line_after_any(
            text,
            ("bool ksu_selinux_hide_running __read_mostly = false;\n",),
            block,
            f"{path} missing fake_status insertion anchor",
        )
    return text


def validate_official_selinux_hide_exports(text: str, path: Path) -> None:
    required = {
        "ksu_selinux_hide_enabled": r"(?m)^\s*bool\s+ksu_selinux_hide_enabled\s+__read_mostly\s*=\s*false\s*;",
        "ksu_selinux_hide_running": r"(?m)^\s*bool\s+ksu_selinux_hide_running\s+__read_mostly\s*=\s*false\s*;",
        "fake_state": r"(?m)^\s*struct\s+selinux_state\s+fake_state\s*;",
        "fake_status_initialize_key": r"(?m)^\s*DEFINE_STATIC_KEY_FALSE\s*\(\s*fake_status_initialize_key\s*\)\s*;",
        "fake_status": r"(?m)^\s*struct\s+page\s*\*\s*fake_status\s*=\s*NULL\s*;",
        "initialize_fake_status": r"(?m)^\s*void\s+initialize_fake_status\s*\(\s*(?:void)?\s*\)\s*\{",
    }
    missing = [name for name, pat in required.items() if not re.search(pat, text)]
    if missing:
        raise SystemExit(f"{path} missing SELinux hide exports: {missing}")

    forbidden = {
        "ksu_selinux_hide_enabled": r"(?m)^\s*(?:static|__maybe_static)\s+bool\s+ksu_selinux_hide_enabled\s+__read_mostly\s*=\s*false\s*;",
        "ksu_selinux_hide_running": r"(?m)^\s*(?:static|__maybe_static)\s+bool\s+ksu_selinux_hide_running\s+__read_mostly\s*=\s*false\s*;",
        "fake_state": r"(?m)^\s*(?:static|__maybe_static)\s+struct\s+selinux_state\s+fake_state\s*;",
        "fake_status_initialize_key": r"(?m)^\s*(?:static|__maybe_static)\s+DEFINE_STATIC_KEY_FALSE\s*\(\s*fake_status_initialize_key\s*\)\s*;",
        "fake_status": r"(?m)^\s*(?:static|__maybe_static)\s+struct\s+page\s*\*\s*fake_status\s*(?:=\s*NULL)?\s*;",
        "initialize_fake_status": r"(?m)^\s*(?:static|__maybe_static)\s+void\s+initialize_fake_status\s*\(",
    }
    stale = [name for name, pat in forbidden.items() if re.search(pat, text)]
    if stale:
        raise SystemExit(f"{path} still has static SELinux hide exports: {stale}")

    if (
        "ksu_resolve_symbol_for_functable_hook(" in text
        or "find_kernel_symbol_exact(" in text
    ) and '#include "infra/symbol_resolver.h"' not in text:
        raise SystemExit(
            f"{path} calls symbol_resolver helpers without including infra/symbol_resolver.h"
        )


def patch_official_selinux_hide(ksu_dir: Path) -> bool:
    path = ksu_dir / "feature/selinux_hide.c"
    if not path.exists():
        return False

    text = path.read_text(encoding="utf-8")
    original = text
    text = ensure_official_selinux_hide_exports(text, path)

    # Guard against partial 10_enable_susfs_for_ksu.patch rejects where hunk #1
    # strips `#include "infra/symbol_resolver.h"` while later hunks leaving
    # symbol_resolver calls intact fail to apply.
    if (
        "ksu_resolve_symbol_for_functable_hook(" in text
        or "find_kernel_symbol_exact(" in text
    ) and '#include "infra/symbol_resolver.h"' not in text:
        text = ensure_include(text, '#include "infra/symbol_resolver.h"', '#include "selinux_hide.h"\n')
        print(f"[PATCH] Restored infra/symbol_resolver.h include in {path}")

    dump_is_pointer = re.search(r"\(\s*\*\s*security_dump_masked_av_fn\s*\)", text) is not None
    compute_is_pointer = re.search(r"\(\s*\*\s*context_struct_compute_av_fn\s*\)", text) is not None

    if dump_is_pointer:
        text = re.sub(
            r"(?m)^([ \t]*)if \(security_dump_masked_av_fn\)\s*$",
            r"\1if (security_dump_masked_av_fn != NULL)",
            text,
        )
    else:
        text = re.sub(
            r'(?m)^([ \t]*)if \(security_dump_masked_av_fn\)\n[ \t]*security_dump_masked_av_fn\(policydb, scontext, tcontext, tclass, masked, "bounds"\);\n',
            r'\1security_dump_masked_av_fn(policydb, scontext, tcontext, tclass, masked, "bounds");\n',
            text,
        )

    if compute_is_pointer:
        text = re.sub(
            r"(?m)^([ \t]*)if \(context_struct_compute_av_fn\) \{\s*$",
            r"\1if (context_struct_compute_av_fn != NULL) {",
            text,
        )
    else:
        text = re.sub(
            r"(?m)^([ \t]*)if \(context_struct_compute_av_fn\) \{\n"
            r"[ \t]*context_struct_compute_av_fn\(policydb, scontext, tcontext, tclass, avd, NULL\);\n"
            r"[ \t]*\} else \{\n"
            r"[ \t]*context_struct_compute_av\(policydb, scontext, tcontext, tclass, avd, NULL\);\n"
            r"[ \t]*\}\n",
            r"\1context_struct_compute_av_fn(policydb, scontext, tcontext, tclass, avd, NULL);\n",
            text,
        )

    validate_official_selinux_hide_exports(text, path)

    if text == original:
        return False
    path.write_text(text, encoding="utf-8")
    print(f"[PATCH] Updated {path} SELinux hide exports")
    return True


def ensure_official_susfs_objects(ksu_dir: Path) -> bool:
    kbuild = ksu_dir / "Kbuild"
    if not kbuild.exists():
        return False

    text = kbuild.read_text(encoding="utf-8")
    missing = []
    if "feature/selinux_hide.o" not in text and (ksu_dir / "feature/selinux_hide.c").exists():
        missing.append("kernelsu-objs += feature/selinux_hide.o")
    if "hook/lsm_hook.o" not in text and (ksu_dir / "hook/lsm_hook.c").exists():
        missing.append("kernelsu-objs += hook/lsm_hook.o")
    if "hook/arm64/patch_memory.o" not in text and (ksu_dir / "hook/arm64/patch_memory.c").exists():
        missing.extend(["ifeq ($(CONFIG_ARM64),y)", "kernelsu-objs += hook/arm64/patch_memory.o", "endif"])
    if not missing:
        return False

    block = "\n".join(["", "# Ensure Official SUSFS hook helper objects are built"] + missing + [""])
    kbuild.write_text(text.rstrip() + "\n" + block, encoding="utf-8")
    print(f"[PATCH] Added missing Official SUSFS objects to {kbuild}")
    return True


def ensure_official_symbol_resolver_exports(ksu_dir: Path) -> bool:
    kbuild = ksu_dir / "Kbuild"
    if (
        (ksu_dir / "infra/symbol_resolver.c").exists()
        and kbuild.exists()
        and re.search(r"(?m)^\s*[^#\n]*infra/symbol_resolver\.o\b", kbuild.read_text(encoding="utf-8"))
    ):
        print("[OK] infra/symbol_resolver.o already built in Kbuild; skipping lsm_hook.c fallback stubs")
        return False

    path = ksu_dir / "hook/lsm_hook.c"
    if not path.exists():
        return False

    text = path.read_text(encoding="utf-8")
    additions = []
    if "myron_ksu_lookup_symbol(" not in text:
        additions.append(
            "#include <linux/kallsyms.h>\n"
            "#include <linux/kernel.h>\n\n"
            "static void *myron_ksu_lookup_symbol(const char *symbol_name)\n"
            "{\n"
            "#ifdef CONFIG_KALLSYMS\n"
            "    unsigned long addr;\n"
            "    char cfi_name[KSYM_NAME_LEN];\n\n"
            "    if (!symbol_name || !symbol_name[0])\n"
            "        return NULL;\n\n"
            "    addr = kallsyms_lookup_name(symbol_name);\n"
            "    if (addr)\n"
            "        return (void *)addr;\n\n"
            '    if (scnprintf(cfi_name, sizeof(cfi_name), "%s%s", symbol_name, ".cfi_jt") >= sizeof(cfi_name))\n'
            "        return NULL;\n\n"
            "    addr = kallsyms_lookup_name(cfi_name);\n"
            "    return addr ? (void *)addr : NULL;\n"
            "#else\n"
            "    return NULL;\n"
            "#endif\n"
            "}\n"
        )
    if not re.search(r"(?m)^\s*void\s+\*\s*ksu_resolve_symbol_for_functable_hook\s*\(", text):
        additions.append("void *ksu_resolve_symbol_for_functable_hook(const char *symbol_name)\n{\n    return myron_ksu_lookup_symbol(symbol_name);\n}\n")
    if not re.search(r"(?m)^\s*unsigned long\s+find_kernel_symbol_exact\s*\(", text):
        additions.append("unsigned long find_kernel_symbol_exact(const char *symbol_name)\n{\n    return (unsigned long)myron_ksu_lookup_symbol(symbol_name);\n}\n")
    if not re.search(r"(?m)^\s*void\s+ksu_init_symbol_resolver\s*\(", text):
        additions.append("void ksu_init_symbol_resolver(void)\n{\n}\n")

    if not additions:
        return False

    block = "\n/* Official SUSFS lsm_hook local symbol resolver fallback exports. */\n" + "\n".join(additions)
    path.write_text(text.rstrip() + "\n" + block, encoding="utf-8")
    print(f"[PATCH] Added fallback symbol resolver exports to {path}")
    return True


def ensure_official_susfs_dispatch_compat(ksu_dir: Path) -> bool:
    path = ksu_dir / "supercall/dispatch.c"
    if not path.exists():
        return False

    text = path.read_text(encoding="utf-8")
    if not any(marker in text for marker in ("SUSFS_MAGIC", "CMD_SUSFS_", "susfs_")):
        return False

    missing = [inc for inc in ("#include <linux/namei.h>", "#include <linux/susfs.h>") if inc not in text]
    if not missing:
        return False

    line = "\n".join(missing) + "\n"
    updated = ensure_line_after_any(
        text,
        ("#include <linux/thread_info.h>\n", "#include <linux/version.h>\n", "#include <linux/uaccess.h>\n"),
        line,
        f"{path} missing include anchor for SUSFS headers",
    )
    path.write_text(updated, encoding="utf-8")
    print(f"[PATCH] Added SUSFS headers to {path}")
    return True


def main() -> int:
    kernel_root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
    ksu_dir = kernel_root / "common/drivers/kernelsu"
    if not ksu_dir.exists():
        raise SystemExit(f"KernelSU driver directory not found: {ksu_dir}")

    print(f"=== Running Official KSU + SuSFS 6.12 compatibility pass on {ksu_dir} ===")

    ensure_susfs_kconfig(ksu_dir)

    init_c = ksu_dir / "core/init.c"
    if not init_c.exists():
        raise SystemExit(f"Missing {init_c}")

    text = init_c.read_text(encoding="utf-8")
    original = text
    text = ensure_line_after(text, "#include <linux/moduleparam.h>\n", "#include <linux/susfs.h>\n")
    text = text.replace('#include "hook/syscall_hook_manager.h"\n', "")
    text = text.replace('#include "hook/syscall_hook.h"\n', "")
    text = ensure_line_after(text, '#include "feature/adb_root.h"\n', '#include "hook/setuid_hook.h"\n')
    text = ensure_line_after(text, '#include "hook/setuid_hook.h"\n', '#include "feature/sucompat.h"\n')
    text = text.replace("bool ksu_late_loaded;\n", "")
    text = re.sub(
        r'\n#if defined\(__x86_64__\)\n#include <asm/cpufeature\.h>\n#include <linux/version\.h>\n#ifndef X86_FEATURE_INDIRECT_SAFE\n#error "FATAL: Your kernel is missing the indirect syscall bypass patches!"\n#endif\n#endif\n',
        "\n",
        text,
        count=1,
    )
    text = replace_function(text, "int __init kernelsu_init(void)", INIT_BODY)
    text = replace_function(text, "void __exit kernelsu_exit(void)", EXIT_BODY)

    if "ksu_late_loaded" in text or "ksu_syscall_hook_manager_" in text:
        raise SystemExit(f"{init_c} still contains incompatible Official SUSFS symbols")
    for req in ("susfs_init();", "ksu_sucompat_init();", "ksu_setuid_hook_init();"):
        if req not in text:
            raise SystemExit(f"{init_c} missing required init call: {req}")

    if text != original:
        init_c.write_text(text, encoding="utf-8")
        print(f"[PATCH] Updated {init_c}")

    include_ksu = ksu_dir / "include/ksu.h"
    if include_ksu.exists():
        header = include_ksu.read_text(encoding="utf-8")
        updated = header.replace("extern bool ksu_late_loaded;\n", "")
        if updated != header:
            include_ksu.write_text(updated, encoding="utf-8")
            print(f"[PATCH] Removed ksu_late_loaded extern from {include_ksu}")

    ensure_official_susfs_objects(ksu_dir)
    patch_official_selinux_hide(ksu_dir)
    ensure_official_symbol_resolver_exports(ksu_dir)
    ensure_official_susfs_dispatch_compat(ksu_dir)
    ensure_official_runtime_compat(ksu_dir)
    ensure_official_boot_event_compat(ksu_dir)
    ensure_official_sulog_argv_compat(ksu_dir)
    ensure_official_app_profile_compat(ksu_dir)
    ensure_official_sucompat_execveat_compat(kernel_root, ksu_dir)

    print("=== Official KSU + SuSFS compatibility pass completed ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
