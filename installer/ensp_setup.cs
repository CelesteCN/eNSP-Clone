// eNSP Clone 单文件安装器（运行时 + 私有 WSL2 发行版 + 内核）
// 运行环境：Windows 11 x64，.NET Framework 4.x（系统自带 csc 编译）
// 安装包格式：PE 启动器 + 紧随其后的 payload + manifest + 16 字节 footer。
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Reflection;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using Microsoft.Win32;

[assembly: AssemblyTitle("eNSP Clone Setup")]
[assembly: AssemblyDescription("eNSP Clone 安装器")]
[assembly: AssemblyCompany("eNSP Clone contributors")]
[assembly: AssemblyProduct("eNSP Clone")]
[assembly: AssemblyCopyright("Copyright (c) 2026 eNSP Clone contributors")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]

namespace EnspSetup
{
    class PayloadEntry
    {
        public string Name;
        public long Offset;
        public long Size;
        public string Sha256;
    }

    class ProcResult
    {
        public int Code;
        public string Out;
        public string Err;
    }

    class OnlinePart
    {
        public string Name;
        public long Size;
        public string Sha256;
    }

    class OnlineRelease
    {
        public string Version;
        public string Tag;
        public string Repo;
        public string BaseUrl;
        public string PayloadName;
        public long PayloadSize;
        public string PayloadSha256;
        public List<OnlinePart> Parts = new List<OnlinePart>();
    }

    class InstallerException : Exception
    {
        public string Code;
        public string Title;
        public string ActionText;
        public string Details;
        public int ExitCode;
        public InstallerException(string code, string title, string message, string action, string details, int exitCode = 1)
            : base(message)
        {
            Code = code; Title = title; ActionText = action; Details = details; ExitCode = exitCode;
        }
    }

    [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
    class ShellLinkCom { }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("000214F9-0000-0000-C000-000000000046")]
    interface IShellLinkW
    {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszFile, int cch, IntPtr pfd, uint fFlags);
        void GetIDList(out IntPtr ppidl);
        void SetIDList(IntPtr pidl);
        void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszName, int cch);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string pszName);
        void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszDir, int cch);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string pszDir);
        void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszArgs, int cch);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string pszArgs);
        void GetHotkey(out ushort pwHotkey);
        void SetHotkey(ushort wHotkey);
        void GetShowCmd(out int piShowCmd);
        void SetShowCmd(int iShowCmd);
        void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszIconPath, int cch, out int piIcon);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string pszIconPath, int iIcon);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string pszPathRel, uint dwReserved);
        void Resolve(IntPtr hwnd, uint fFlags);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string pszFile);
    }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("0000010b-0000-0000-C000-000000000046")]
    interface IPersistFile
    {
        void GetClassID(out Guid pClassID);
        [PreserveSig] int IsDirty();
        void Load([MarshalAs(UnmanagedType.LPWStr)] string pszFileName, uint dwMode);
        void Save([MarshalAs(UnmanagedType.LPWStr)] string pszFileName, [MarshalAs(UnmanagedType.Bool)] bool fRemember);
        void SaveCompleted([MarshalAs(UnmanagedType.LPWStr)] string pszFileName);
        void GetCurFile([MarshalAs(UnmanagedType.LPWStr)] out string ppszFileName);
    }

    class Program
    {
        const string VERSION = "1.0.0";
        const string DEFAULT_DISTRO = "ensp-clone";
        const string KERNEL_NAME = "bzImage-wsl-tipc-kvm";
        const string BACKEND_NAME = "backend.tar";
        const string ROOTFS_NAME = "rootfs.tar.gz";
        const string APP_NAME = "eNSP-Clone.exe";
        static readonly byte[] FOOTER_MAGIC = Encoding.ASCII.GetBytes("ENSPPK1\0");
        const string UNINSTALL_GUI_B64 =
            "cGFyYW0oDQogICAgW3N0cmluZ10kU3RhdGVGaWxlID0gIiIsDQogICAgW3N3aXRjaF0kU2lsZW50DQopDQoNCiRFcnJvckFjdGlvblByZWZlcmVuY2UgPSAi" +
            "U3RvcCINCg0KZnVuY3Rpb24gUmVhZC1TdGF0ZShbc3RyaW5nXSRwYXRoKSB7DQogICAgJHN0YXRlID0gQHt9DQogICAgaWYgKCRwYXRoIC1hbmQgKFRlc3Qt" +
            "UGF0aCAtTGl0ZXJhbFBhdGggJHBhdGgpKSB7DQogICAgICAgIGZvcmVhY2ggKCRsaW5lIGluIFtTeXN0ZW0uSU8uRmlsZV06OlJlYWRBbGxMaW5lcygkcGF0" +
            "aCwgW1N5c3RlbS5UZXh0LkVuY29kaW5nXTo6VVRGOCkpIHsNCiAgICAgICAgICAgICRpZHggPSAkbGluZS5JbmRleE9mKCc9JykNCiAgICAgICAgICAgIGlm" +
            "ICgkaWR4IC1ndCAwKSB7DQogICAgICAgICAgICAgICAgJHN0YXRlWyRsaW5lLlN1YnN0cmluZygwLCAkaWR4KS5UcmltKCldID0gJGxpbmUuU3Vic3RyaW5n" +
            "KCRpZHggKyAxKS5UcmltKCkNCiAgICAgICAgICAgIH0NCiAgICAgICAgfQ0KICAgIH0NCiAgICByZXR1cm4gJHN0YXRlDQp9DQoNCiRzdGF0ZSA9IFJlYWQt" +
            "U3RhdGUgJFN0YXRlRmlsZQ0KJGRlZmF1bHRSb290ID0gaWYgKFRlc3QtUGF0aCAtTGl0ZXJhbFBhdGggJ0Q6XCcpIHsgJ0Q6XGVuc3AnIH0gZWxzZSB7IEpv" +
            "aW4tUGF0aCAkZW52OkxPQ0FMQVBQREFUQSAnZU5TUC1DbG9uZScgfQ0KJGluc3RhbGxEaXIgPSBpZiAoJHN0YXRlLkNvbnRhaW5zS2V5KCdpbnN0YWxsX2Rp" +
            "cicpKSB7ICRzdGF0ZVsnaW5zdGFsbF9kaXInXSB9IGVsc2UgeyAkZGVmYXVsdFJvb3QgfQ0KJGRpc3RybyA9IGlmICgkc3RhdGUuQ29udGFpbnNLZXkoJ2Rp" +
            "c3RybycpKSB7ICRzdGF0ZVsnZGlzdHJvJ10gfSBlbHNlIHsgJ2Vuc3AtY2xvbmUnIH0NCiR1c2VyRGF0YSA9IGlmICgkc3RhdGUuQ29udGFpbnNLZXkoJ3Vz" +
            "ZXJfZGF0YV9kaXInKSkgeyAkc3RhdGVbJ3VzZXJfZGF0YV9kaXInXSB9IGVsc2UgeyAkZGVmYXVsdFJvb3QgfQ0KJHVuaW5zdGFsbGVyID0gaWYgKCRzdGF0" +
            "ZS5Db250YWluc0tleSgndW5pbnN0YWxsZXJfZXhlJykpIHsgJHN0YXRlWyd1bmluc3RhbGxlcl9leGUnXSB9IGVsc2UgeyBKb2luLVBhdGggJGluc3RhbGxE" +
            "aXIgJ2FwcFxlTlNQLUNsb25lLVVuaW5zdGFsbC5leGUnIH0NCiRsb2dEaXIgPSBKb2luLVBhdGggJHVzZXJEYXRhICdsb2dzJw0KJHN0YW1wID0gR2V0LURh" +
            "dGUgLUZvcm1hdCAneXl5eU1NZGQtSEhtbXNzJw0KJGJhY2t1cERlZmF1bHQgPSBKb2luLVBhdGggJHVzZXJEYXRhICgiYmFja3VwLSIgKyAkc3RhbXApDQoN" +
            "CmZ1bmN0aW9uIEludm9rZS1Vbmluc3RhbGwoW3N0cmluZ10kYmFja3VwRGlyLCBbYm9vbF0kZGVsZXRlRGF0YSwgW2Jvb2xdJHJlc3RvcmVDZmcpIHsNCiAg" +
            "ICBpZiAoLW5vdCAoVGVzdC1QYXRoIC1MaXRlcmFsUGF0aCAkdW5pbnN0YWxsZXIpKSB7DQogICAgICAgIHRocm93ICLmib7kuI3liLDljbjovb3nqIvluo/v" +
            "vJokdW5pbnN0YWxsZXIiDQogICAgfQ0KICAgICRhcmdzTGlzdCA9IEAoJy0tdW5pbnN0YWxsJywgJy0teWVzJywgIi0tc3RhdGUtZmlsZT0kU3RhdGVGaWxl" +
            "IikNCiAgICBpZiAoJGJhY2t1cERpcikgeyAkYXJnc0xpc3QgKz0gIi0tYmFja3VwLWRpcj0kYmFja3VwRGlyIiB9DQogICAgaWYgKCRkZWxldGVEYXRhKSB7" +
            "ICRhcmdzTGlzdCArPSAnLS1kZWxldGUtdXNlci1kYXRhJyB9DQogICAgaWYgKCRyZXN0b3JlQ2ZnKSB7ICRhcmdzTGlzdCArPSAnLS1yZXN0b3JlLXdzbGNv" +
            "bmZpZycgfSBlbHNlIHsgJGFyZ3NMaXN0ICs9ICctLW5vLXJlc3RvcmUtd3NsY29uZmlnJyB9DQogICAgJHBzaSA9IE5ldy1PYmplY3QgU3lzdGVtLkRpYWdu" +
            "b3N0aWNzLlByb2Nlc3NTdGFydEluZm8NCiAgICAkcHNpLkZpbGVOYW1lID0gJHVuaW5zdGFsbGVyDQogICAgJHBzaS5Bcmd1bWVudHMgPSAoJGFyZ3NMaXN0" +
            "IHwgRm9yRWFjaC1PYmplY3Qgew0KICAgICAgICBpZiAoJF8gLW1hdGNoICdccycpIHsgJyInICsgKCRfIC1yZXBsYWNlICciJywgJ1wiJykgKyAnIicgfSBl" +
            "bHNlIHsgJF8gfQ0KICAgIH0pIC1qb2luICcgJw0KICAgICRwc2kuVXNlU2hlbGxFeGVjdXRlID0gJGZhbHNlDQogICAgJHBzaS5DcmVhdGVOb1dpbmRvdyA9" +
            "ICR0cnVlDQogICAgJHBzaS5SZWRpcmVjdFN0YW5kYXJkT3V0cHV0ID0gJHRydWUNCiAgICAkcHNpLlJlZGlyZWN0U3RhbmRhcmRFcnJvciA9ICR0cnVlDQog" +
            "ICAgJHBzaS5TdGFuZGFyZE91dHB1dEVuY29kaW5nID0gW1N5c3RlbS5UZXh0LkVuY29kaW5nXTo6VVRGOA0KICAgICRwc2kuU3RhbmRhcmRFcnJvckVuY29k" +
            "aW5nID0gW1N5c3RlbS5UZXh0LkVuY29kaW5nXTo6VVRGOA0KICAgICRwID0gTmV3LU9iamVjdCBTeXN0ZW0uRGlhZ25vc3RpY3MuUHJvY2Vzcw0KICAgICRw" +
            "LlN0YXJ0SW5mbyA9ICRwc2kNCiAgICBbdm9pZF0kcC5TdGFydCgpDQogICAgJG91dCA9ICRwLlN0YW5kYXJkT3V0cHV0LlJlYWRUb0VuZCgpDQogICAgJGVy" +
            "ciA9ICRwLlN0YW5kYXJkRXJyb3IuUmVhZFRvRW5kKCkNCiAgICAkcC5XYWl0Rm9yRXhpdCgpDQogICAgcmV0dXJuIEB7IGNvZGUgPSAkcC5FeGl0Q29kZTsg" +
            "b3V0cHV0ID0gKCRvdXQgKyAiYG4iICsgJGVycikuVHJpbSgpIH0NCn0NCg0KaWYgKCRTaWxlbnQpIHsNCiAgICAkciA9IEludm9rZS1Vbmluc3RhbGwgIiIg" +
            "JGZhbHNlICR0cnVlDQogICAgV3JpdGUtT3V0cHV0ICRyLm91dHB1dA0KICAgIHRyeSB7IFJlbW92ZS1JdGVtIC1MaXRlcmFsUGF0aCAkUFNDb21tYW5kUGF0" +
            "aCAtRm9yY2UgLUVycm9yQWN0aW9uIFNpbGVudGx5Q29udGludWUgfSBjYXRjaCB7IH0NCiAgICB0cnkgeyAkZCA9IFNwbGl0LVBhdGggLVBhcmVudCAkUFND" +
            "b21tYW5kUGF0aDsgaWYgKChHZXQtQ2hpbGRJdGVtIC1MaXRlcmFsUGF0aCAkZCAtRm9yY2UgLUVycm9yQWN0aW9uIFNpbGVudGx5Q29udGludWUgfCBNZWFz" +
            "dXJlLU9iamVjdCkuQ291bnQgLWVxIDApIHsgUmVtb3ZlLUl0ZW0gLUxpdGVyYWxQYXRoICRkIC1Gb3JjZSAtRXJyb3JBY3Rpb24gU2lsZW50bHlDb250aW51" +
            "ZSB9IH0gY2F0Y2ggeyB9DQogICAgZXhpdCAkci5jb2RlDQp9DQoNCkFkZC1UeXBlIC1Bc3NlbWJseU5hbWUgU3lzdGVtLldpbmRvd3MuRm9ybXMNCkFkZC1U" +
            "eXBlIC1Bc3NlbWJseU5hbWUgU3lzdGVtLkRyYXdpbmcNCltTeXN0ZW0uV2luZG93cy5Gb3Jtcy5BcHBsaWNhdGlvbl06OkVuYWJsZVZpc3VhbFN0eWxlcygp" +
            "DQoNCiRmb3JtID0gTmV3LU9iamVjdCBTeXN0ZW0uV2luZG93cy5Gb3Jtcy5Gb3JtDQokZm9ybS5UZXh0ID0gImVOU1Ag5YWL6ZqGIOWNuOi9vSINCiRmb3Jt" +
            "LlNpemUgPSBOZXctT2JqZWN0IFN5c3RlbS5EcmF3aW5nLlNpemUoNjgwLCA2MjApDQokZm9ybS5TdGFydFBvc2l0aW9uID0gIkNlbnRlclNjcmVlbiINCiRm" +
            "b3JtLkZvcm1Cb3JkZXJTdHlsZSA9ICJGaXhlZERpYWxvZyINCiRmb3JtLk1heGltaXplQm94ID0gJGZhbHNlDQokZm9ybS5NaW5pbWl6ZUJveCA9ICRmYWxz" +
            "ZQ0KDQokdGl0bGUgPSBOZXctT2JqZWN0IFN5c3RlbS5XaW5kb3dzLkZvcm1zLkxhYmVsDQokdGl0bGUuVGV4dCA9ICLljbjovb0gZU5TUCDlhYvpmoYiDQok" +
            "dGl0bGUuRm9udCA9IE5ldy1PYmplY3QgU3lzdGVtLkRyYXdpbmcuRm9udCgiTWljcm9zb2Z0IFlhSGVpIFVJIiwgMTQsIFtTeXN0ZW0uRHJhd2luZy5Gb250" +
            "U3R5bGVdOjpCb2xkKQ0KJHRpdGxlLkxvY2F0aW9uID0gTmV3LU9iamVjdCBTeXN0ZW0uRHJhd2luZy5Qb2ludCgyMCwgMTYpDQokdGl0bGUuU2l6ZSA9IE5l" +
            "dy1PYmplY3QgU3lzdGVtLkRyYXdpbmcuU2l6ZSg2MjAsIDMyKQ0KJGZvcm0uQ29udHJvbHMuQWRkKCR0aXRsZSkNCg0KJGRlc2MgPSBOZXctT2JqZWN0IFN5" +
            "c3RlbS5XaW5kb3dzLkZvcm1zLkxhYmVsDQokZGVzYy5UZXh0ID0gIuWNuOi9veWJjeivt+ehruiupOS4i+aWueWIoOmZpOS4juS/neeVmea4heWNleOAgum7" +
            "mOiupOS4jeS8muWIoOmZpOS9oOeahOaLk+aJkeOAgeaKk+WMheWSjOWvvOWHuumVnOWDj+OAgiINCiRkZXNjLkxvY2F0aW9uID0gTmV3LU9iamVjdCBTeXN0" +
            "ZW0uRHJhd2luZy5Qb2ludCgyMCwgNTIpDQokZGVzYy5TaXplID0gTmV3LU9iamVjdCBTeXN0ZW0uRHJhd2luZy5TaXplKDYyMCwgMjQpDQokZm9ybS5Db250" +
            "cm9scy5BZGQoJGRlc2MpDQoNCiRkZWxHcm91cCA9IE5ldy1PYmplY3QgU3lzdGVtLldpbmRvd3MuRm9ybXMuR3JvdXBCb3gNCiRkZWxHcm91cC5UZXh0ID0g" +
            "IuWwhuWIoOmZpCINCiRkZWxHcm91cC5Mb2NhdGlvbiA9IE5ldy1PYmplY3QgU3lzdGVtLkRyYXdpbmcuUG9pbnQoMjAsIDg0KQ0KJGRlbEdyb3VwLlNpemUg" +
            "PSBOZXctT2JqZWN0IFN5c3RlbS5EcmF3aW5nLlNpemUoNjIwLCAxMzIpDQokZm9ybS5Db250cm9scy5BZGQoJGRlbEdyb3VwKQ0KJGRlbFRleHQgPSBOZXct" +
            "T2JqZWN0IFN5c3RlbS5XaW5kb3dzLkZvcm1zLkxhYmVsDQokZGVsVGV4dC5UZXh0ID0gKCLigKIg5LiT55SoIFdTTDIg5Y+R6KGM54mIICIgKyAkZGlzdHJv" +
            "ICsgIiDlj4rlhbYgVkhEWO+8iOWQjuerr+aVsOaNruOAgURvY2tlciDplZzlg4/lkozlrrnlmajnirbmgIHvvIlgcmBuIiArDQogICAgIuKAoiDnqIvluo/n" +
            "m67lvZUgIiArIChKb2luLVBhdGggJGluc3RhbGxEaXIgJ2FwcCcpICsgIiDkuK3nmoQgZU5TUC1DbG9uZS5leGUg5ZKM5Y246L295ZmoYHJgbiIgKw0KICAg" +
            "ICLigKIg5qGM6Z2i5LiO5byA5aeL6I+c5Y2V5Lit55qEIGVOU1Ag5YWL6ZqG5b+r5o235pa55byPYHJgbiIgKw0KICAgICLigKIg5a6J6KOF5pel5b+X44CB" +
            "5Li05pe25a6J6KOF54q25oCBL+WGheaguOaWh+S7tu+8iOiiq+WNoOeUqOaXtuS/neeVmeW5tuaPkOekuu+8iWByYG4iICsNCiAgICAi4oCiIOS7heW9kyAu" +
            "d3NsY29uZmlnIOS7jeaYr+WuieijheWGmeWFpeWAvOS4lOWkh+S7veWtmOWcqOaXtu+8jOaBouWkjeWuieijheWJjemFjee9riIpDQokZGVsVGV4dC5Mb2Nh" +
            "dGlvbiA9IE5ldy1PYmplY3QgU3lzdGVtLkRyYXdpbmcuUG9pbnQoMTIsIDIyKQ0KJGRlbFRleHQuU2l6ZSA9IE5ldy1PYmplY3QgU3lzdGVtLkRyYXdpbmcu" +
            "U2l6ZSg1OTYsIDEwMCkNCiRkZWxHcm91cC5Db250cm9scy5BZGQoJGRlbFRleHQpDQoNCiRrZWVwR3JvdXAgPSBOZXctT2JqZWN0IFN5c3RlbS5XaW5kb3dz" +
            "LkZvcm1zLkdyb3VwQm94DQoka2VlcEdyb3VwLlRleHQgPSAi6buY6K6k5L+d55WZ77yI5LiN5Yig6Zmk77yJIg0KJGtlZXBHcm91cC5Mb2NhdGlvbiA9IE5l" +
            "dy1PYmplY3QgU3lzdGVtLkRyYXdpbmcuUG9pbnQoMjAsIDIyNCkNCiRrZWVwR3JvdXAuU2l6ZSA9IE5ldy1PYmplY3QgU3lzdGVtLkRyYXdpbmcuU2l6ZSg2" +
            "MjAsIDgwKQ0KJGZvcm0uQ29udHJvbHMuQWRkKCRrZWVwR3JvdXApDQoka2VlcFRleHQgPSBOZXctT2JqZWN0IFN5c3RlbS5XaW5kb3dzLkZvcm1zLkxhYmVs" +
            "DQoka2VlcFRleHQuVGV4dCA9ICgi55So5oi35ouT5omR5LiO5a6e6aqMICIgKyAoSm9pbi1QYXRoICR1c2VyRGF0YSAnbGFicycpICsgIuOAgeaKk+WMhSAi" +
            "ICsgKEpvaW4tUGF0aCAkdXNlckRhdGEgJ2NhcHR1cmVzJykgKyAi44CBYHJgbiIgKw0KICAgICLlr7zlh7ov6ZWc5YOP55uu5b2VICIgKyAoSm9pbi1QYXRo" +
            "ICR1c2VyRGF0YSAnZXhwb3J0JykgKyAi44CB6K6+572uICIgKyAoSm9pbi1QYXRoICR1c2VyRGF0YSAnc2V0dGluZ3MuanNvbicpICsgIuOAgeaXpeW/l+eb" +
            "ruW9leOAgiIpDQoka2VlcFRleHQuTG9jYXRpb24gPSBOZXctT2JqZWN0IFN5c3RlbS5EcmF3aW5nLlBvaW50KDEyLCAyMikNCiRrZWVwVGV4dC5TaXplID0g" +
            "TmV3LU9iamVjdCBTeXN0ZW0uRHJhd2luZy5TaXplKDU5NiwgNTApDQoka2VlcEdyb3VwLkNvbnRyb2xzLkFkZCgka2VlcFRleHQpDQoNCiRiYWNrdXBDaGsg" +
            "PSBOZXctT2JqZWN0IFN5c3RlbS5XaW5kb3dzLkZvcm1zLkNoZWNrQm94DQokYmFja3VwQ2hrLlRleHQgPSAi5Y246L295YmN5aSH5Lu95ouT5omR5LiO55So" +
            "5oi35pWw5o2u5Yiw77yaIg0KJGJhY2t1cENoay5DaGVja2VkID0gJHRydWUNCiRiYWNrdXBDaGsuTG9jYXRpb24gPSBOZXctT2JqZWN0IFN5c3RlbS5EcmF3" +
            "aW5nLlBvaW50KDIwLCAzMTYpDQokYmFja3VwQ2hrLlNpemUgPSBOZXctT2JqZWN0IFN5c3RlbS5EcmF3aW5nLlNpemUoMjUwLCAyNCkNCiRmb3JtLkNvbnRy" +
            "b2xzLkFkZCgkYmFja3VwQ2hrKQ0KJGJhY2t1cEJveCA9IE5ldy1PYmplY3QgU3lzdGVtLldpbmRvd3MuRm9ybXMuVGV4dEJveA0KJGJhY2t1cEJveC5UZXh0" +
            "ID0gJGJhY2t1cERlZmF1bHQNCiRiYWNrdXBCb3guTG9jYXRpb24gPSBOZXctT2JqZWN0IFN5c3RlbS5EcmF3aW5nLlBvaW50KDI3MCwgMzE2KQ0KJGJhY2t1" +
            "cEJveC5TaXplID0gTmV3LU9iamVjdCBTeXN0ZW0uRHJhd2luZy5TaXplKDI5MCwgMjQpDQokZm9ybS5Db250cm9scy5BZGQoJGJhY2t1cEJveCkNCiRicm93" +
            "c2VCdG4gPSBOZXctT2JqZWN0IFN5c3RlbS5XaW5kb3dzLkZvcm1zLkJ1dHRvbg0KJGJyb3dzZUJ0bi5UZXh0ID0gIua1j+iniC4uLiINCiRicm93c2VCdG4u" +
            "TG9jYXRpb24gPSBOZXctT2JqZWN0IFN5c3RlbS5EcmF3aW5nLlBvaW50KDU2NiwgMzE1KQ0KJGJyb3dzZUJ0bi5TaXplID0gTmV3LU9iamVjdCBTeXN0ZW0u" +
            "RHJhd2luZy5TaXplKDc0LCAyNikNCiRicm93c2VCdG4uQWRkX0NsaWNrKHsNCiAgICAkZGxnID0gTmV3LU9iamVjdCBTeXN0ZW0uV2luZG93cy5Gb3Jtcy5G" +
            "b2xkZXJCcm93c2VyRGlhbG9nDQogICAgJGRsZy5EZXNjcmlwdGlvbiA9ICLpgInmi6nnlKjmiLfmlbDmja7lpIfku73nm67lvZUiDQogICAgaWYgKCRkbGcu" +
            "U2hvd0RpYWxvZygpIC1lcSBbU3lzdGVtLldpbmRvd3MuRm9ybXMuRGlhbG9nUmVzdWx0XTo6T0spIHsgJGJhY2t1cEJveC5UZXh0ID0gJGRsZy5TZWxlY3Rl" +
            "ZFBhdGggfQ0KfSkNCiRmb3JtLkNvbnRyb2xzLkFkZCgkYnJvd3NlQnRuKQ0KDQokZGVsZXRlQ2hrID0gTmV3LU9iamVjdCBTeXN0ZW0uV2luZG93cy5Gb3Jt" +
            "cy5DaGVja0JveA0KJGRlbGV0ZUNoay5UZXh0ID0gIuWQjOaXtuWIoOmZpOeUqOaIt+aLk+aJkeOAgeaKk+WMheS4juiuvue9ru+8iOS4jeWPr+aBouWkje+8" +
            "m2V4cG9ydCDnm67lvZXlp4vnu4jkv53nlZnvvIkiDQokZGVsZXRlQ2hrLkZvcmVDb2xvciA9IFtTeXN0ZW0uRHJhd2luZy5Db2xvcl06OkZpcmVicmljaw0K" +
            "JGRlbGV0ZUNoay5Mb2NhdGlvbiA9IE5ldy1PYmplY3QgU3lzdGVtLkRyYXdpbmcuUG9pbnQoMjAsIDM1MCkNCiRkZWxldGVDaGsuU2l6ZSA9IE5ldy1PYmpl" +
            "Y3QgU3lzdGVtLkRyYXdpbmcuU2l6ZSg2MjAsIDI0KQ0KJGRlbGV0ZUNoay5BZGRfQ2xpY2soew0KICAgIGlmICgkZGVsZXRlQ2hrLkNoZWNrZWQpIHsNCiAg" +
            "ICAgICAgJGFuc3dlciA9IFtTeXN0ZW0uV2luZG93cy5Gb3Jtcy5NZXNzYWdlQm94XTo6U2hvdygkZm9ybSwNCiAgICAgICAgICAgICLov5nkvJrliKDpmaQg" +
            "bGFic+OAgWNhcHR1cmVzIOS4jiBzZXR0aW5ncy5qc29u77yM5LiU5peg5rOV5oGi5aSN44CC56Gu5a6a6KaB5Yig6Zmk55So5oi35pWw5o2u5ZCX77yfIiwN" +
            "CiAgICAgICAgICAgICLnoa7orqTliKDpmaTnlKjmiLfmlbDmja4iLCAiWWVzTm8iLCAiV2FybmluZyIpDQogICAgICAgIGlmICgkYW5zd2VyIC1uZSBbU3lz" +
            "dGVtLldpbmRvd3MuRm9ybXMuRGlhbG9nUmVzdWx0XTo6WWVzKSB7ICRkZWxldGVDaGsuQ2hlY2tlZCA9ICRmYWxzZSB9DQogICAgfQ0KfSkNCiRmb3JtLkNv" +
            "bnRyb2xzLkFkZCgkZGVsZXRlQ2hrKQ0KDQokcmVzdG9yZUNoayA9IE5ldy1PYmplY3QgU3lzdGVtLldpbmRvd3MuRm9ybXMuQ2hlY2tCb3gNCiRyZXN0b3Jl" +
            "Q2hrLlRleHQgPSAi5aaC5p6cIC53c2xjb25maWcg5pyq6KKr55So5oi35L+u5pS577yM5YiZ5oGi5aSN5a6J6KOF5YmN5aSH5Lu977yI5LiN6KaG55uW55So" +
            "5oi36Ieq5a6a5LmJ6YWN572u77yJIg0KJHJlc3RvcmVDaGsuQ2hlY2tlZCA9ICR0cnVlDQokcmVzdG9yZUNoay5Mb2NhdGlvbiA9IE5ldy1PYmplY3QgU3lz" +
            "dGVtLkRyYXdpbmcuUG9pbnQoMjAsIDM4MCkNCiRyZXN0b3JlQ2hrLlNpemUgPSBOZXctT2JqZWN0IFN5c3RlbS5EcmF3aW5nLlNpemUoNjIwLCAyNCkNCiRm" +
            "b3JtLkNvbnRyb2xzLkFkZCgkcmVzdG9yZUNoaykNCg0KJGxvZ0JveCA9IE5ldy1PYmplY3QgU3lzdGVtLldpbmRvd3MuRm9ybXMuVGV4dEJveA0KJGxvZ0Jv" +
            "eC5NdWx0aWxpbmUgPSAkdHJ1ZQ0KJGxvZ0JveC5TY3JvbGxCYXJzID0gIlZlcnRpY2FsIg0KJGxvZ0JveC5SZWFkT25seSA9ICR0cnVlDQokbG9nQm94Lkxv" +
            "Y2F0aW9uID0gTmV3LU9iamVjdCBTeXN0ZW0uRHJhd2luZy5Qb2ludCgyMCwgNDE0KQ0KJGxvZ0JveC5TaXplID0gTmV3LU9iamVjdCBTeXN0ZW0uRHJhd2lu" +
            "Zy5TaXplKDYyMCwgMTEyKQ0KJGxvZ0JveC5Gb250ID0gTmV3LU9iamVjdCBTeXN0ZW0uRHJhd2luZy5Gb250KCJDb25zb2xhcyIsIDkpDQokbG9nQm94LlRl" +
            "eHQgPSAi54K55Ye744CM5byA5aeL5Y246L2944CN5ZCO5pi+56S657uT5p6c44CCIg0KJGZvcm0uQ29udHJvbHMuQWRkKCRsb2dCb3gpDQoNCiRzdGFydEJ0" +
            "biA9IE5ldy1PYmplY3QgU3lzdGVtLldpbmRvd3MuRm9ybXMuQnV0dG9uDQokc3RhcnRCdG4uVGV4dCA9ICLlvIDlp4vljbjovb0iDQokc3RhcnRCdG4uTG9j" +
            "YXRpb24gPSBOZXctT2JqZWN0IFN5c3RlbS5EcmF3aW5nLlBvaW50KDQzMCwgNTQwKQ0KJHN0YXJ0QnRuLlNpemUgPSBOZXctT2JqZWN0IFN5c3RlbS5EcmF3" +
            "aW5nLlNpemUoMTAwLCAzMCkNCiRmb3JtLkNvbnRyb2xzLkFkZCgkc3RhcnRCdG4pDQokY2FuY2VsQnRuID0gTmV3LU9iamVjdCBTeXN0ZW0uV2luZG93cy5G" +
            "b3Jtcy5CdXR0b24NCiRjYW5jZWxCdG4uVGV4dCA9ICLlj5bmtogiDQokY2FuY2VsQnRuLkxvY2F0aW9uID0gTmV3LU9iamVjdCBTeXN0ZW0uRHJhd2luZy5Q" +
            "b2ludCg1NDAsIDU0MCkNCiRjYW5jZWxCdG4uU2l6ZSA9IE5ldy1PYmplY3QgU3lzdGVtLkRyYXdpbmcuU2l6ZSgxMDAsIDMwKQ0KJGNhbmNlbEJ0bi5BZGRf" +
            "Q2xpY2soeyAkZm9ybS5DbG9zZSgpIH0pDQokZm9ybS5Db250cm9scy5BZGQoJGNhbmNlbEJ0bikNCg0KJHN0YXJ0QnRuLkFkZF9DbGljayh7DQogICAgJHN0" +
            "YXJ0QnRuLkVuYWJsZWQgPSAkZmFsc2UNCiAgICAkY2FuY2VsQnRuLkVuYWJsZWQgPSAkZmFsc2UNCiAgICAkYnJvd3NlQnRuLkVuYWJsZWQgPSAkZmFsc2UN" +
            "CiAgICAkYmFja3VwQ2hrLkVuYWJsZWQgPSAkZmFsc2UNCiAgICAkZGVsZXRlQ2hrLkVuYWJsZWQgPSAkZmFsc2UNCiAgICAkcmVzdG9yZUNoay5FbmFibGVk" +
            "ID0gJGZhbHNlDQogICAgJGZvcm0uVGV4dCA9ICJlTlNQIOWFi+mahiDljbjovb3vvIjmraPlnKjmuIXnkIbvvIzor7fnqI3lgJkuLi7vvIkiDQogICAgW1N5" +
            "c3RlbS5XaW5kb3dzLkZvcm1zLkFwcGxpY2F0aW9uXTo6RG9FdmVudHMoKQ0KICAgICRiYWNrdXBEaXIgPSBpZiAoJGJhY2t1cENoay5DaGVja2VkKSB7ICRi" +
            "YWNrdXBCb3guVGV4dC5UcmltKCkgfSBlbHNlIHsgIiIgfQ0KICAgIHRyeSB7DQogICAgICAgICRyID0gSW52b2tlLVVuaW5zdGFsbCAkYmFja3VwRGlyIChb" +
            "Ym9vbF0kZGVsZXRlQ2hrLkNoZWNrZWQpIChbYm9vbF0kcmVzdG9yZUNoay5DaGVja2VkKQ0KICAgICAgICAkbG9nQm94LlRleHQgPSAkci5vdXRwdXQNCiAg" +
            "ICAgICAgaWYgKCRyLmNvZGUgLWVxIDApIHsNCiAgICAgICAgICAgICRmb3JtLlRleHQgPSAiZU5TUCDlhYvpmoYg5Y246L295a6M5oiQIg0KICAgICAgICAg" +
            "ICAgW3ZvaWRdW1N5c3RlbS5XaW5kb3dzLkZvcm1zLk1lc3NhZ2VCb3hdOjpTaG93KCRmb3JtLA0KICAgICAgICAgICAgICAgICLljbjovb3lrozmiJDjgIJg" +
            "cmBuYHJgbiIgKyAkbG9nQm94LlRleHQsICJlTlNQIOWFi+mahiDljbjovb0iLA0KICAgICAgICAgICAgICAgICJPSyIsICJJbmZvcm1hdGlvbiIpDQogICAg" +
            "ICAgIH0gZWxzZSB7DQogICAgICAgICAgICAkZm9ybS5UZXh0ID0gImVOU1Ag5YWL6ZqGIOWNuOi9veacquWujOWFqOaIkOWKnyINCiAgICAgICAgICAgIFt2" +
            "b2lkXVtTeXN0ZW0uV2luZG93cy5Gb3Jtcy5NZXNzYWdlQm94XTo6U2hvdygkZm9ybSwNCiAgICAgICAgICAgICAgICAi5Y246L295pyq5a6M5YWo5oiQ5Yqf" +
            "77yM6K+35p+l55yL5LiL5pa55pel5b+X5ZCO6YeN6K+V44CCYHJgbmByYG4iICsgJGxvZ0JveC5UZXh0LA0KICAgICAgICAgICAgICAgICJlTlNQIOWFi+ma" +
            "hiDljbjovb0iLCAiT0siLCAiV2FybmluZyIpDQogICAgICAgIH0NCiAgICB9IGNhdGNoIHsNCiAgICAgICAgJGxvZ0JveC5UZXh0ID0gIuWNuOi9veWksei0" +
            "pe+8miIgKyAkXy5FeGNlcHRpb24uTWVzc2FnZQ0KICAgICAgICBbdm9pZF1bU3lzdGVtLldpbmRvd3MuRm9ybXMuTWVzc2FnZUJveF06OlNob3coJGZvcm0s" +
            "ICRsb2dCb3guVGV4dCwgImVOU1Ag5YWL6ZqGIOWNuOi9vSIsICJPSyIsICJFcnJvciIpDQogICAgfQ0KICAgICRjYW5jZWxCdG4uRW5hYmxlZCA9ICR0cnVl" +
            "DQogICAgJGNhbmNlbEJ0bi5UZXh0ID0gIuWFs+mXrSINCn0pDQoNCiRmb3JtLkFkZF9TaG93bih7DQogICAgaWYgKCRTaWxlbnQpIHsgJGZvcm0uQ2xvc2Uo" +
            "KSB9DQp9KQ0KW3ZvaWRdJGZvcm0uU2hvd0RpYWxvZygpDQp0cnkgeyBSZW1vdmUtSXRlbSAtTGl0ZXJhbFBhdGggJFBTQ29tbWFuZFBhdGggLUZvcmNlIC1F" +
            "cnJvckFjdGlvbiBTaWxlbnRseUNvbnRpbnVlIH0gY2F0Y2ggeyB9DQp0cnkgeyAkZCA9IFNwbGl0LVBhdGggLVBhcmVudCAkUFNDb21tYW5kUGF0aDsgaWYg" +
            "KChHZXQtQ2hpbGRJdGVtIC1MaXRlcmFsUGF0aCAkZCAtRm9yY2UgLUVycm9yQWN0aW9uIFNpbGVudGx5Q29udGludWUgfCBNZWFzdXJlLU9iamVjdCkuQ291" +
            "bnQgLWVxIDApIHsgUmVtb3ZlLUl0ZW0gLUxpdGVyYWxQYXRoICRkIC1Gb3JjZSAtRXJyb3JBY3Rpb24gU2lsZW50bHlDb250aW51ZSB9IH0gY2F0Y2ggeyB9" +
            "DQo=";
        const string WSL_MSI_NAME = "wsl.2.7.3.0.x64.msi";
        static readonly string[] IMAGE_PAYLOAD_NAMES = new string[] {
            "images/ensp-cloud_1.0.0.tar",
            "images/ensp-euleros-base_1.0.0.tar",
            "images/ensp-lite_Lite-25.101.001-x86_64.tar",
            "images/ensp-pc-sta_fixed.tar",
            "images/ensp-pc_1.0.0.tar",
            "images/ensp-svrp_1.0.0.tar",
        };
        static readonly string[] REQUIRED_IMAGE_TARS = new string[] {
            "localhost_ensp-cloud_1.0.0.tar",
            "localhost_ensp-euleros-base_1.0.0.tar",
            "localhost_ensp-lite_Lite-25.101.001-x86_64.tar",
            "ensp-pc-sta_fixed.tar",
            "localhost_ensp-pc_1.0.0.tar",
            "localhost_ensp-svrp_1.0.0.tar",
        };
        static readonly string[] REQUIRED_IMAGE_TAGS = new string[] {
            "localhost/ensp-cloud:1.0.0",
            "localhost/ensp-euleros-base:1.0.0",
            "localhost/ensp-lite:Lite-25.101.001-x86_64",
            "localhost/ensp-pc-sta:fixed",
            "localhost/ensp-pc:1.0.0",
            "localhost/ensp-svrp:1.0.0",
        };
        const long MIN_FREE_BYTES_FULL = 20L * 1024 * 1024 * 1024;
        const long MIN_FREE_BYTES_NO_IMAGES = 4L * 1024 * 1024 * 1024;
        static string LogPath = "";

        // D 盘可用时保持历史默认 D:\ensp；只有 C 盘等单分区机器回退到 LocalAppData\eNSP-Clone。
        static string DefaultRootDir()
        {
            try
            {
                DriveInfo d = new DriveInfo("D");
                if (d.IsReady && d.DriveType == DriveType.Fixed) return @"D:\ensp";
            }
            catch { }
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (String.IsNullOrEmpty(local))
                local = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "AppData", "Local");
            return Path.Combine(local, "eNSP-Clone");
        }

        static void Log(string msg)
        {
            string line = "[" + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "] " + msg;
            Console.WriteLine(line);
            if (!String.IsNullOrEmpty(LogPath))
            {
                try { File.AppendAllText(LogPath, line + "\r\n", new UTF8Encoding(false)); }
                catch { }
            }
        }

        static void Fail(string msg)
        {
            Log("错误: " + msg);
            throw new InstallerException("E-INSTALLER", "安装器无法继续", msg,
                "请查看日志并修复问题后重试。", "");
        }

        static string QuoteArg(string s)
        {
            if (s == null) return "\"\"";
            if (s.Length > 0 && s.IndexOfAny(new char[] { ' ', '\t', '"' }) < 0) return s;
            StringBuilder sb = new StringBuilder();
            sb.Append('"');
            int bs = 0;
            foreach (char c in s)
            {
                if (c == '\\') { bs++; continue; }
                if (c == '"')
                {
                    sb.Append('\\', bs * 2 + 1);
                    sb.Append('"');
                    bs = 0;
                    continue;
                }
                if (bs > 0) { sb.Append('\\', bs); bs = 0; }
                sb.Append(c);
            }
            sb.Append('\\', bs * 2);
            sb.Append('"');
            return sb.ToString();
        }

        static ProcResult RunProc(string file, string args, int timeoutMs, bool show)
        {
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = file;
            psi.Arguments = args;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            StringBuilder so = new StringBuilder();
            StringBuilder se = new StringBuilder();
            Process p = new Process();
            p.StartInfo = psi;
            p.OutputDataReceived += delegate(object s, DataReceivedEventArgs e)
            {
                if (e.Data != null)
                {
                    so.AppendLine(e.Data);
                    if (show) Console.WriteLine(e.Data);
                }
            };
            p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e)
            {
                if (e.Data != null)
                {
                    se.AppendLine(e.Data);
                    if (show) Console.Error.WriteLine(e.Data);
                }
            };
            try { p.Start(); }
            catch (Exception ex)
            {
                ProcResult er = new ProcResult();
                er.Code = 127; er.Out = ""; er.Err = ex.Message;
                return er;
            }
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
            if (timeoutMs <= 0) p.WaitForExit();
            else if (!p.WaitForExit(timeoutMs))
            {
                try { p.Kill(); } catch { }
                Log("命令超时: " + file + " " + args);
            }
            p.WaitForExit();
            ProcResult r = new ProcResult();
            r.Code = p.ExitCode;
            r.Out = so.ToString();
            r.Err = se.ToString();
            return r;
        }

        static ProcResult RunWsl(string args, int timeoutMs, bool show)
        {
            int code; string stdout, stderr;
            RunRaw("wsl.exe", args, timeoutMs, out code, out stdout, out stderr);
            if (show)
            {
                if (!String.IsNullOrEmpty(stdout)) Console.WriteLine(stdout.TrimEnd('\n'));
                if (!String.IsNullOrEmpty(stderr)) Console.Error.WriteLine(stderr.TrimEnd('\n'));
            }
            ProcResult r = new ProcResult();
            r.Code = code; r.Out = stdout; r.Err = stderr;
            return r;
        }

        static string ToWslPath(string winPath)
        {
            string full = Path.GetFullPath(winPath);
            if (full.Length >= 2 && full[1] == ':')
            {
                string drive = full.Substring(0, 1).ToLowerInvariant();
                string rest = full.Substring(2).Replace('\\', '/');
                return "/mnt/" + drive + rest;
            }
            return full.Replace('\\', '/');
        }

        static string GetSha256(Stream s)
        {
            using (SHA256 sha = SHA256.Create())
            {
                byte[] hash = sha.ComputeHash(s);
                StringBuilder sb = new StringBuilder();
                foreach (byte b in hash) sb.Append(b.ToString("x2"));
                return sb.ToString();
            }
        }

        static string GetFileSha256(string path)
        {
            using (FileStream fs = File.OpenRead(path)) return GetSha256(fs);
        }

        static void CopyRange(FileStream src, long offset, long size, string dest)
        {
            src.Seek(offset, SeekOrigin.Begin);
            using (FileStream dst = new FileStream(dest, FileMode.Create, FileAccess.Write, FileShare.None))
            {
                byte[] buf = new byte[1024 * 1024];
                long left = size;
                while (left > 0)
                {
                    int want = (int)Math.Min(buf.Length, left);
                    int got = src.Read(buf, 0, want);
                    if (got <= 0) throw new IOException("payload 读取提前结束");
                    dst.Write(buf, 0, got);
                    left -= got;
                }
            }
        }

        static void CheckEntryHash(FileStream exe, PayloadEntry e, long payloadStart)
        {
            exe.Seek(payloadStart + e.Offset, SeekOrigin.Begin);
            using (SHA256 sha = SHA256.Create())
            {
                byte[] buf = new byte[1024 * 1024];
                long left = e.Size;
                while (left > 0)
                {
                    int want = (int)Math.Min(buf.Length, left);
                    int got = exe.Read(buf, 0, want);
                    if (got <= 0) throw new IOException("payload 读取提前结束: " + e.Name);
                    sha.TransformBlock(buf, 0, got, null, 0);
                    left -= got;
                }
                sha.TransformFinalBlock(new byte[0], 0, 0);
                StringBuilder sb = new StringBuilder();
                foreach (byte b in sha.Hash) sb.Append(b.ToString("x2"));
                string gotHex = sb.ToString();
                if (!String.Equals(gotHex, e.Sha256, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("payload 哈希不匹配: " + e.Name + " 期望 " + e.Sha256 + " 实际 " + gotHex);
            }
        }

        static Dictionary<string, PayloadEntry> ReadManifestFromFile(string path, out long payloadStart, out long fileSize)
        {
            using (FileStream fs = File.OpenRead(path))
            {
                fileSize = fs.Length;
                if (fileSize < 16) throw new InvalidDataException("payload 文件过短");
                fs.Seek(-16, SeekOrigin.End);
                byte[] footer = new byte[16];
                int got = fs.Read(footer, 0, 16);
                if (got != 16) throw new InvalidDataException("footer 读取失败");
                for (int i = 0; i < 8; i++)
                    if (footer[8 + i] != FOOTER_MAGIC[i]) throw new InvalidDataException("footer 标识不匹配（不是有效的 payload）");
                long manifestLen = BitConverter.ToInt64(footer, 0);
                long manifestStart = fileSize - 16 - manifestLen;
                if (manifestLen <= 0 || manifestLen > 1024 * 1024 || manifestStart < 0)
                    throw new InvalidDataException("manifest 长度非法");
                fs.Seek(manifestStart, SeekOrigin.Begin);
                byte[] mb = new byte[manifestLen];
                int off = 0;
                while (off < mb.Length)
                {
                    int n = fs.Read(mb, off, mb.Length - off);
                    if (n <= 0) throw new InvalidDataException("manifest 读取失败");
                    off += n;
                }
                string text = Encoding.UTF8.GetString(mb);
                Dictionary<string, PayloadEntry> entries = new Dictionary<string, PayloadEntry>();
                long payloadSize = -1;
                foreach (string raw in text.Split(new char[] { '\n' }))
                {
                    string line = raw.Trim();
                    if (line.Length == 0) continue;
                    string[] parts = line.Split('\t');
                    if (parts[0] == "SIZE" && parts.Length == 2) payloadSize = Int64.Parse(parts[1]);
                    else if (parts[0] == "FILE" && parts.Length == 5)
                    {
                        PayloadEntry e = new PayloadEntry();
                        e.Name = parts[1];
                        e.Offset = Int64.Parse(parts[2]);
                        e.Size = Int64.Parse(parts[3]);
                        e.Sha256 = parts[4];
                        entries[e.Name] = e;
                    }
                }
                if (payloadSize < 0) throw new InvalidDataException("manifest 缺少 SIZE");
                payloadStart = manifestStart - payloadSize;
                if (payloadStart < 0) throw new InvalidDataException("payload 起点非法");
                foreach (PayloadEntry e in entries.Values)
                    if (e.Offset < 0 || e.Size < 0 || e.Offset + e.Size > payloadSize)
                        throw new InvalidDataException("payload 条目越界: " + e.Name);
                return entries;
            }
        }

        static Dictionary<string, PayloadEntry> ReadManifest(string exePath, out string payloadPath, out long payloadStart, out long exeSize)
        {
            // 优先读取内嵌在 exe 尾部的单文件 payload
            try
            {
                Dictionary<string, PayloadEntry> embedded = ReadManifestFromFile(exePath, out payloadStart, out exeSize);
                payloadPath = exePath;
                return embedded;
            }
            catch (InvalidDataException embeddedError)
            {
                // 回退到同目录的离线 payload（离线交付 ZIP 解压后的形态）
                string sibling = Path.Combine(Path.GetDirectoryName(exePath),
                    "eNSP-Clone-Payload.dat");
                if (!File.Exists(sibling))
                    throw new InvalidDataException("未找到内嵌 payload，也未找到同目录的 eNSP-Clone-Payload.dat。请将离线安装包完整解压后再运行 Set" + "up.exe（原始原因: " + embeddedError.Message + "）");
                Dictionary<string, PayloadEntry> ext = ReadManifestFromFile(sibling, out payloadStart, out exeSize);
                payloadPath = sibling;
                return ext;
            }
        }

        // ===== 阶段 6：GitHub Releases 在线分卷下载、校验、断点续传与缓存合并 =====

        const string ONLINE_MANIFEST_RESOURCE = "eNSP.OnlineReleaseManifest.txt";
        const long MAX_RELEASE_PART_BYTES = 2147483647L; // GitHub Release 单附件必须小于 2 GiB
        static string CachedDownloadDir = "";
        static string CachedPayloadPath = "";

        static string FormatBytes(long bytes)
        {
            if (bytes >= 1073741824L) return (bytes / 1048576.0).ToString("0.0") + " MiB (" + (bytes / 1073741824.0).ToString("0.00") + " GiB)";
            if (bytes >= 1048576L) return (bytes / 1048576.0).ToString("0.0") + " MiB";
            if (bytes >= 1024L) return (bytes / 1024.0).ToString("0.0") + " KiB";
            return bytes + " B";
        }

        static bool IsHex64(string s)
        {
            return !String.IsNullOrEmpty(s) && s.Length == 64 && Regex.IsMatch(s, "^[0-9a-fA-F]{64}$");
        }

        static bool IsSafePartName(string name)
        {
            if (String.IsNullOrEmpty(name)) return false;
            if (name.IndexOf('/') >= 0 || name.IndexOf('\\') >= 0 || name == "." || name == ".." || name.IndexOf("..") >= 0) return false;
            return Regex.IsMatch(name, @"^[A-Za-z0-9._-]+$");
        }

        static bool IsLoopbackHost(string host)
        {
            if (String.IsNullOrEmpty(host)) return false;
            string h = host.Trim('[', ']').ToLowerInvariant();
            return h == "localhost" || h == "127.0.0.1" || h == "::1";
        }

        static string ValidateDownloadUrl(string raw)
        {
            Uri u;
            if (String.IsNullOrWhiteSpace(raw) || !Uri.TryCreate(raw, UriKind.Absolute, out u))
                throw new InstallerException("E-DOWNLOAD-URL", "下载地址无效", "无法解析下载地址: " + (raw ?? "(空)"),
                    "请检查网络或使用 --download-base 指定有效的 HTTPS 地址。", "");
            if (u.Scheme == Uri.UriSchemeHttps) return raw;
            if (u.Scheme == Uri.UriSchemeHttp && IsLoopbackHost(u.Host)) return raw;
            throw new InstallerException("E-DOWNLOAD-URL", "下载地址不安全",
                "只允许从 HTTPS 下载，当前地址协议为 " + u.Scheme + "。",
                "请使用官方 GitHub Releases HTTPS 地址；http 仅允许本机环回测试地址。", "url=" + raw);
        }

        static string ReadOnlineManifestResource()
        {
            Assembly asm = Assembly.GetExecutingAssembly();
            Stream s = asm.GetManifestResourceStream(ONLINE_MANIFEST_RESOURCE);
            if (s == null)
            {
                foreach (string n in asm.GetManifestResourceNames())
                {
                    if (n.EndsWith("OnlineReleaseManifest.txt", StringComparison.OrdinalIgnoreCase))
                    {
                        s = asm.GetManifestResourceStream(n);
                        break;
                    }
                }
            }
            if (s == null) return "";
            using (s)
            using (StreamReader sr = new StreamReader(s, Encoding.UTF8))
                return sr.ReadToEnd();
        }

        static bool TryLoadOnlineRelease(out OnlineRelease rel)
        {
            rel = null;
            string text = ReadOnlineManifestResource();
            if (String.IsNullOrWhiteSpace(text)) return false;
            OnlineRelease r = new OnlineRelease();
            foreach (string raw in text.Replace("\r\n", "\n").Replace("\r", "\n").Split('\n'))
            {
                string line = raw.Trim();
                if (line.Length == 0) continue;
                string[] p = line.Split('\t');
                if (p.Length == 2 && p[0] == "VERSION") r.Version = p[1].Trim();
                else if (p.Length == 2 && p[0] == "TAG") r.Tag = p[1].Trim();
                else if (p.Length == 2 && p[0] == "REPO") r.Repo = p[1].Trim();
                else if (p.Length == 2 && p[0] == "BASE_URL") r.BaseUrl = p[1].Trim();
                else if (p.Length == 2 && p[0] == "PAYLOAD_NAME") r.PayloadName = p[1].Trim();
                else if (p.Length == 2 && p[0] == "PAYLOAD_SIZE") r.PayloadSize = Int64.Parse(p[1].Trim());
                else if (p.Length == 2 && p[0] == "PAYLOAD_SHA256") r.PayloadSha256 = p[1].Trim();
                else if (p.Length == 4 && p[0] == "PART")
                {
                    OnlinePart part = new OnlinePart();
                    part.Name = p[1].Trim(); part.Size = Int64.Parse(p[2].Trim()); part.Sha256 = p[3].Trim();
                    r.Parts.Add(part);
                }
            }
            if (String.IsNullOrEmpty(r.Version) || String.IsNullOrEmpty(r.PayloadName) || r.PayloadSize <= 0
                || !IsSafePartName(r.PayloadName) || !IsHex64(r.PayloadSha256) || r.Parts.Count == 0)
                throw new InstallerException("E-ONLINE-MANIFEST", "内嵌 Release 清单损坏",
                    "安装器内的在线发布清单字段不完整或格式错误。", "请重新下载官方 Setup.exe。", "");
            long sum = 0;
            foreach (OnlinePart part in r.Parts)
            {
                if (!IsSafePartName(part.Name) || part.Size <= 0 || part.Size > MAX_RELEASE_PART_BYTES || !IsHex64(part.Sha256))
                    throw new InstallerException("E-ONLINE-MANIFEST", "内嵌 Release 清单损坏",
                        "分卷条目非法: " + (part.Name ?? "(空)"), "请重新下载官方 Setup.exe。", "size=" + part.Size);
                sum += part.Size;
                if (sum < 0) throw new InstallerException("E-ONLINE-MANIFEST", "分卷总大小溢出", "分卷大小总和非法。", "请重新下载官方 Setup.exe。", "");
            }
            if (sum != r.PayloadSize)
                throw new InstallerException("E-ONLINE-MANIFEST", "分卷大小与 Payload 不一致",
                    "分卷总和 " + sum + " 字节，Payload 声明 " + r.PayloadSize + " 字节。", "请重新下载官方 Setup.exe。", "");
            if (String.IsNullOrEmpty(r.BaseUrl) && !String.IsNullOrEmpty(r.Repo) && !String.IsNullOrEmpty(r.Tag))
                r.BaseUrl = "https://github.com/" + r.Repo + "/releases/download/" + r.Tag;
            ValidateDownloadUrl(r.BaseUrl);
            rel = r;
            return true;
        }

        static long GetFreeBytesForPath(string path)
        {
            string root = Path.GetPathRoot(Path.GetFullPath(path));
            DriveInfo di = new DriveInfo(root);
            return di.AvailableFreeSpace;
        }

        static void EnsureDiskForDownload(string cacheDir, OnlineRelease rel, string stage)
        {
            long free = GetFreeBytesForPath(cacheDir);
            long needPeak = rel.PayloadSize > (Int64.MaxValue - 268435456L) / 2 ? Int64.MaxValue : rel.PayloadSize * 2 + 268435456L;
            long needAfter = rel.PayloadSize > Int64.MaxValue - MIN_FREE_BYTES_FULL ? Int64.MaxValue : rel.PayloadSize + MIN_FREE_BYTES_FULL;
            long need = Math.Max(needPeak, needAfter);
            if (free < need)
            {
                throw new InstallerException("E-DISK-SPACE", "下载安装所需磁盘空间不足",
                    "目标磁盘可用 " + FormatBytes(free) + "，在线下载、合并并安装至少需要 " + FormatBytes(need)
                    + "（分卷与合并缓存峰值，以及安装所需的 " + FormatBytes(MIN_FREE_BYTES_FULL) + " 余量）。",
                    "请释放安装目录所在磁盘空间后重试；已校验分卷会保留以支持断点续传。",
                    "stage=" + stage + " cacheDir=" + cacheDir + " need=" + need + " free=" + free);
            }
            Log("磁盘空间检查通过（" + stage + "）: 可用 " + FormatBytes(free) + "，需要至少 " + FormatBytes(need));
        }

        static void EnsureDiskDuringDownload(string cacheDir, OnlineRelease rel, long remainingBytes)
        {
            long free = GetFreeBytesForPath(cacheDir);
            long need = remainingBytes + rel.PayloadSize + 134217728L;
            if (need < remainingBytes || free < need)
            {
                throw new InstallerException("E-DISK-SPACE", "下载过程中磁盘空间不足",
                    "目标磁盘剩余可用 " + FormatBytes(free) + "，完成剩余下载并合并至少需要 " + FormatBytes(need) + "。",
                    "请释放安装目录所在磁盘空间后重新运行，已下载片段会保留用于断点续传。",
                    "cacheDir=" + cacheDir + " free=" + free + " need=" + need);
            }
        }

        static HttpWebResponse SendDownloadGet(string rawUrl, long rangeStart, string etag)
        {
            string url = ValidateDownloadUrl(rawUrl);
            for (int redirect = 0; redirect < 12; redirect++)
            {
                Uri uri = new Uri(url);
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(uri);
                req.Method = "GET";
                req.UserAgent = "eNSP-Clone-Setup/" + VERSION;
                req.AllowAutoRedirect = false;
                req.Timeout = 45000;
                req.ReadWriteTimeout = 45000;
                req.KeepAlive = true;
                if (IsLoopbackHost(uri.Host)) req.Proxy = null;
                if (rangeStart > 0)
                {
                    req.AddRange(rangeStart);
                    if (!String.IsNullOrEmpty(etag)) req.Headers[HttpRequestHeader.IfRange] = etag;
                }
                HttpWebResponse resp = null;
                try { resp = (HttpWebResponse)req.GetResponse(); }
                catch (WebException we)
                {
                    resp = we.Response as HttpWebResponse;
                    if (resp == null) throw;
                }
                int status = (int)resp.StatusCode;
                if (status == 301 || status == 302 || status == 303 || status == 307 || status == 308)
                {
                    string loc = resp.Headers["Location"];
                    resp.Close();
                    if (String.IsNullOrEmpty(loc)) throw new IOException("HTTP 重定向缺少 Location 地址");
                    Uri nextUri = new Uri(uri, loc);
                    string next = nextUri.AbsoluteUri;
                    Log("下载地址重定向 -> " + nextUri.GetLeftPart(UriPartial.Path));
                    url = ValidateDownloadUrl(next);
                    continue;
                }
                return resp;
            }
            throw new IOException("HTTP 重定向次数过多");
        }

        static void SaveEtagFile(string metaPath, string etag)
        {
            try
            {
                if (String.IsNullOrEmpty(etag)) TryDeleteFile(metaPath, false);
                else File.WriteAllText(metaPath, etag, new UTF8Encoding(false));
            }
            catch { }
        }

        static void DownloadPartAttempt(OnlinePart part, string baseUrl, string tempPath, string metaPath)
        {
            string finalUrl = baseUrl.TrimEnd('/') + "/" + part.Name;
            long have = File.Exists(tempPath) ? new FileInfo(tempPath).Length : 0;
            if (have == part.Size) return;
            if (have > part.Size)
            {
                TryDeleteFile(tempPath, false);
                TryDeleteFile(metaPath, false);
                have = 0;
            }
            string etag = (have > 0 && File.Exists(metaPath)) ? File.ReadAllText(metaPath, Encoding.UTF8).Trim() : "";
            if (have == 0) TryDeleteFile(metaPath, false);
            if (have > 0) Log("继续下载分卷 " + part.Name + ": 已有 " + FormatBytes(have) + " / " + FormatBytes(part.Size));
            else Log("下载分卷 " + part.Name + " (" + FormatBytes(part.Size) + "): " + finalUrl);
            HttpWebResponse resp = SendDownloadGet(finalUrl, have, etag);
            try
            {
                int status = (int)resp.StatusCode;
                if (status == 404 || status == 401 || status == 403)
                {
                    throw new InstallerException("E-DOWNLOAD-HTTP", "Release 分卷不存在或无权访问",
                        "下载 " + part.Name + " 返回 HTTP " + status + "。",
                        "请确认网络可访问 GitHub Releases，或使用 --download-base 指定镜像；不要绕过 TLS 校验。",
                        "url=" + finalUrl + " status=" + status);
                }
                if (status == 416)
                {
                    throw new IOException("HTTP 416 Range Not Satisfiable（将校验收到的片段或从头重试）");
                }
                if (status != 200 && status != 206)
                {
                    throw new IOException("HTTP " + status + " " + resp.StatusDescription);
                }
                string respEtag = resp.Headers["ETag"] ?? "";
                bool append = false;
                long startOffset = 0;
                if (status == 206)
                {
                    string range = resp.Headers["Content-Range"] ?? "";
                    string expectedPrefix = "bytes " + have + "-";
                    if (have <= 0 || !range.StartsWith(expectedPrefix, StringComparison.OrdinalIgnoreCase))
                        throw new IOException("服务器返回的 Content-Range 与断点不一致: " + range);
                    if (have > 0 && !String.IsNullOrEmpty(etag) && !String.IsNullOrEmpty(respEtag) && !String.Equals(etag, respEtag, StringComparison.Ordinal))
                    {
                        TryDeleteFile(tempPath, false);
                        TryDeleteFile(metaPath, false);
                        throw new IOException("服务器分卷 ETag 已变化，丢弃旧片段并将从头下载");
                    }
                    append = true;
                    startOffset = have;
                }
                else
                {
                    if (have > 0) Log("服务器返回 200（不支持续传或 If-Range 不匹配），从头下载分卷 " + part.Name);
                    append = false;
                    startOffset = 0;
                    if (File.Exists(tempPath)) TryDeleteFile(tempPath, false);
                }
                SaveEtagFile(metaPath, respEtag);
                using (Stream rs = resp.GetResponseStream())
                using (FileStream fs = new FileStream(tempPath, append ? FileMode.Append : FileMode.Create, FileAccess.Write, FileShare.Read))
                {
                    byte[] buf = new byte[1024 * 1024];
                    long written = append ? have : 0;
                    int nextPct = (int)(written * 100L / part.Size) + 10;
                    if (nextPct > 100) nextPct = 100;
                    while (true)
                    {
                        int n = rs.Read(buf, 0, buf.Length);
                        if (n <= 0) break;
                        fs.Write(buf, 0, n);
                        written += n;
                        if (written > part.Size) throw new IOException("服务器返回的数据超过分卷声明大小");
                        int pct = (int)(written * 100L / part.Size);
                        if (pct >= nextPct || written == part.Size)
                        {
                            Log("分卷进度 " + part.Name + ": " + FormatBytes(written) + " / " + FormatBytes(part.Size) + " (" + pct + "%)");
                            nextPct = pct + 10;
                            if (nextPct > 100) nextPct = 100;
                        }
                    }
                    fs.Flush();
                }
                long finalLen = File.Exists(tempPath) ? new FileInfo(tempPath).Length : 0;
                if (finalLen != part.Size)
                    throw new IOException("下载连接提前结束: 已收到 " + finalLen + " / " + part.Size + " 字节");
            }
            finally
            {
                try { resp.Close(); } catch { }
            }
        }

        static void DownloadPart(OnlineRelease rel, OnlinePart part, string baseUrl, string cacheDir, int maxAttempts, int delayMs)
        {
            string finalPath = Path.Combine(cacheDir, part.Name);
            string tempPath = finalPath + ".part";
            string metaPath = tempPath + ".etag";
            if (File.Exists(finalPath))
            {
                long len = new FileInfo(finalPath).Length;
                if (len == part.Size && String.Equals(GetFileSha256(finalPath), part.Sha256, StringComparison.OrdinalIgnoreCase))
                {
                    Log("分卷已存在且校验一致，跳过下载: " + part.Name);
                    return;
                }
                Log("已存在的分卷校验不一致，重新下载: " + part.Name);
                TryDeleteFile(finalPath, false);
            }
            int attempts = maxAttempts < 1 ? 1 : maxAttempts;
            string lastError = "";
            string lastCode = "E-DOWNLOAD-FAILED";
            for (int attempt = 1; attempt <= attempts; attempt++)
            {
                try
                {
                    lastCode = "E-DOWNLOAD-FAILED";
                    DownloadPartAttempt(part, baseUrl, tempPath, metaPath);
                    if (!File.Exists(tempPath)) throw new IOException("下载完成后缺少缓存分卷文件");
                    long len = new FileInfo(tempPath).Length;
                    if (len != part.Size) throw new IOException("分卷大小不匹配: 期望 " + part.Size + " 实际 " + len);
                    string got = GetFileSha256(tempPath);
                    if (!String.Equals(got, part.Sha256, StringComparison.OrdinalIgnoreCase))
                    {
                        lastCode = "E-DOWNLOAD-HASH";
                        TryDeleteFile(tempPath, false);
                        TryDeleteFile(metaPath, false);
                        throw new IOException("分卷 SHA-256 不匹配: 期望 " + part.Sha256 + " 实际 " + got);
                    }
                    if (File.Exists(finalPath)) TryDeleteFile(finalPath, false);
                    File.Move(tempPath, finalPath);
                    TryDeleteFile(metaPath, false);
                    Log("分卷下载与 SHA-256 校验通过: " + part.Name + " (" + FormatBytes(part.Size) + ")");
                    return;
                }
                catch (InstallerException) { throw; }
                catch (Exception ex)
                {
                    lastError = FlattenException(ex);
                    long freeNow = GetFreeBytesForPath(cacheDir);
                    if (lastCode != "E-DOWNLOAD-HASH")
                    {
                        if (freeNow < 64L * 1024L * 1024L) lastCode = "E-DISK-SPACE";
                        else lastCode = (ex.Message.IndexOf("HTTP 4", StringComparison.OrdinalIgnoreCase) >= 0) ? "E-DOWNLOAD-HTTP" : "E-DOWNLOAD-FAILED";
                    }
                    long have = File.Exists(tempPath) ? new FileInfo(tempPath).Length : 0;
                    Log("分卷失败（第 " + attempt + "/" + attempts + " 次）: " + part.Name + ": " + ex.Message + "；保留已下载 " + FormatBytes(have) + "；磁盘可用 " + FormatBytes(freeNow));
                    if (attempt < attempts)
                    {
                        int wait = delayMs * attempt;
                        if (wait > 30000) wait = 30000;
                        if (wait < 0) wait = 0;
                        if (wait > 0) Thread.Sleep(wait);
                    }
                }
            }
            bool diskFailure = lastCode == "E-DISK-SPACE";
            throw new InstallerException(lastCode, diskFailure ? "下载过程中磁盘空间不足" : "分卷下载失败",
                (diskFailure ? "下载分卷 " + part.Name + " 时目标磁盘空间不足（" : "分卷 " + part.Name + " 在 " + attempts + " 次尝试后仍未成功: ") + lastError,
                diskFailure ? "请释放安装目录所在磁盘空间后重新运行，已下载片段会保留用于断点续传。" : "请检查网络后重新运行 Setup.exe，已下载片段会继续断点续传；也可用 --cache-dir 指定其他磁盘。",
                "baseUrl=" + baseUrl + " cache=" + cacheDir + " part=" + part.Name);
        }

        static void CleanupPartFiles(OnlineRelease rel, string cacheDir)
        {
            if (rel == null || String.IsNullOrEmpty(cacheDir)) return;
            foreach (OnlinePart part in rel.Parts)
            {
                TryDeleteFile(Path.Combine(cacheDir, part.Name), false);
                TryDeleteFile(Path.Combine(cacheDir, part.Name + ".part"), false);
                TryDeleteFile(Path.Combine(cacheDir, part.Name + ".part.etag"), false);
            }
        }

        static string PrepareOnlinePayload(string installDir, string baseOverride, int maxAttempts, int delayMs, string cacheOverride)
        {
            OnlineRelease rel;
            if (!TryLoadOnlineRelease(out rel)) return "";
            string baseUrl = ValidateDownloadUrl(String.IsNullOrEmpty(baseOverride) ? rel.BaseUrl : baseOverride).TrimEnd('/');
            string cacheDir = String.IsNullOrEmpty(cacheOverride) ? Path.Combine(installDir, "wsl", "download-cache") : Path.GetFullPath(cacheOverride);
            Directory.CreateDirectory(cacheDir);
            string mergedPath = Path.Combine(cacheDir, rel.PayloadName);
            CachedDownloadDir = cacheDir;
            CachedPayloadPath = mergedPath;
            Log("在线发布清单: repo=" + rel.Repo + " tag=" + rel.Tag + " version=" + rel.Version + " 分卷=" + rel.Parts.Count + " payload=" + FormatBytes(rel.PayloadSize));
            Log("在线下载源: " + baseUrl + "；缓存目录: " + cacheDir);
            if (File.Exists(mergedPath))
            {
                long len = new FileInfo(mergedPath).Length;
                if (len == rel.PayloadSize && String.Equals(GetFileSha256(mergedPath), rel.PayloadSha256, StringComparison.OrdinalIgnoreCase))
                {
                    Log("发现已校验的缓存 Payload，跳过重复下载: " + mergedPath);
                    CleanupPartFiles(rel, cacheDir);
                    return mergedPath;
                }
                Log("缓存 Payload 校验不一致，删除并重新下载合并: " + mergedPath);
                TryDeleteFile(mergedPath, false);
            }
            EnsureDiskForDownload(cacheDir, rel, "下载前");
            int idx = 0;
            foreach (OnlinePart part in rel.Parts)
            {
                idx++;
                long remaining = 0;
                for (int j = idx - 1; j < rel.Parts.Count; j++) remaining += rel.Parts[j].Size;
                EnsureDiskDuringDownload(cacheDir, rel, remaining);
                Log("[" + idx + "/" + rel.Parts.Count + "] 准备分卷 " + part.Name);
                DownloadPart(rel, part, baseUrl, cacheDir, maxAttempts, delayMs);
            }
            long freeBeforeMerge = GetFreeBytesForPath(cacheDir);
            if (freeBeforeMerge < rel.PayloadSize + 134217728L)
                throw new InstallerException("E-DISK-SPACE", "合并分卷磁盘空间不足",
                    "合并 Payload 至少还需要 " + FormatBytes(rel.PayloadSize + 134217728L) + "，当前可用 " + FormatBytes(freeBeforeMerge) + "。",
                    "请释放目标磁盘空间后重试，已校验分卷会保留。", "cacheDir=" + cacheDir);
            string tmpMerged = mergedPath + ".tmp";
            TryDeleteFile(tmpMerged, false);
            try
            {
                Log("合并 " + rel.Parts.Count + " 个分卷并计算完整 Payload SHA-256...");
                string gotPayload;
                using (FileStream outFs = File.Create(tmpMerged))
                using (SHA256 sha = SHA256.Create())
                {
                    byte[] buf = new byte[1024 * 1024];
                    long total = 0;
                    foreach (OnlinePart part in rel.Parts)
                    {
                        string partPath = Path.Combine(cacheDir, part.Name);
                        using (FileStream inFs = File.OpenRead(partPath))
                        {
                            int n;
                            while ((n = inFs.Read(buf, 0, buf.Length)) > 0)
                            {
                                sha.TransformBlock(buf, 0, n, null, 0);
                                outFs.Write(buf, 0, n);
                                total += n;
                            }
                        }
                    }
                    sha.TransformFinalBlock(new byte[0], 0, 0);
                    outFs.Flush();
                    StringBuilder sb = new StringBuilder();
                    foreach (byte b in sha.Hash) sb.Append(b.ToString("x2"));
                    gotPayload = sb.ToString();
                    if (total != rel.PayloadSize || !String.Equals(gotPayload, rel.PayloadSha256, StringComparison.OrdinalIgnoreCase))
                        throw new InstallerException("E-PAYLOAD-HASH", "Payload 完整校验失败",
                            "合并后大小=" + total + "，SHA-256=" + gotPayload + "，与发布清单不一致。",
                            "请清理缓存后重新下载；已校验分卷会保留用于排查。", "expected=" + rel.PayloadSha256);
                }
                try
                {
                    long pStart, pFileSize;
                    ReadManifestFromFile(tmpMerged, out pStart, out pFileSize);
                    if (pStart != 0)
                        throw new InvalidDataException("合并 Payload 的 manifest 起点不为 0: " + pStart);
                }
                catch (Exception ex)
                {
                    throw new InstallerException("E-PAYLOAD-MANIFEST", "Payload 内部清单校验失败",
                        "合并后的 Payload 无法解析内部 manifest: " + ex.Message, "请清理缓存后重新下载。", "");
                }
                if (File.Exists(mergedPath)) File.Delete(mergedPath);
                File.Move(tmpMerged, mergedPath);
            }
            catch (InstallerException) { TryDeleteFile(tmpMerged, false); throw; }
            catch (Exception ex)
            {
                TryDeleteFile(tmpMerged, false);
                throw new InstallerException("E-PAYLOAD-MERGE", "合并分卷失败",
                    "合并或校验分卷时发生错误: " + ex.Message, "请检查磁盘空间与权限后重试，已校验分卷会保留。", FlattenException(ex));
            }
            Log("分卷合并与完整 SHA-256 校验通过: " + rel.PayloadName + " (" + FormatBytes(rel.PayloadSize) + ")");
            CleanupPartFiles(rel, cacheDir);
            return mergedPath;
        }

        static void CleanupDownloadCache(string dir, bool includeStableExe = false)
        {
            if (String.IsNullOrEmpty(dir)) return;
            string stable = Path.Combine(dir, "eNSP-Clone-Setup-Resume.exe");
            if (includeStableExe) TryDeleteFile(stable, false);
            if (Directory.Exists(dir))
            {
                if (TryDeleteDir(dir, false)) Log("已清理下载缓存目录: " + dir);
                else Log("警告: 下载缓存目录未完全清理，可手动删除: " + dir);
            }
        }

        static string GetOnlineReleaseInfo()
        {
            OnlineRelease rel;
            if (!TryLoadOnlineRelease(out rel)) return "";
            StringBuilder sb = new StringBuilder();
            sb.AppendLine("RELEASE_VERSION=" + rel.Version);
            sb.AppendLine("RELEASE_TAG=" + rel.Tag);
            sb.AppendLine("RELEASE_REPO=" + rel.Repo);
            sb.AppendLine("RELEASE_BASE_URL=" + rel.BaseUrl);
            sb.AppendLine("PAYLOAD_NAME=" + rel.PayloadName);
            sb.AppendLine("PAYLOAD_SIZE=" + rel.PayloadSize);
            sb.AppendLine("PAYLOAD_SHA256=" + rel.PayloadSha256);
            foreach (OnlinePart p in rel.Parts)
                sb.AppendLine("PART=" + p.Name + "\t" + p.Size + "\t" + p.Sha256);
            return sb.ToString();
        }

        static string GetRequired(Dictionary<string, PayloadEntry> entries, string name)
        {
            if (!entries.ContainsKey(name)) throw new InvalidDataException("安装包缺少 payload: " + name);
            return name;
        }

        static string ReadWslConfig(string path)
        {
            if (!File.Exists(path)) return "";
            byte[] raw = File.ReadAllBytes(path);
            if (raw.Length >= 2 && ((raw[0] == 0xFF && raw[1] == 0xFE) || (raw[0] == 0xFE && raw[1] == 0xFF)))
                return Encoding.Unicode.GetString(raw);
            return Encoding.UTF8.GetString(raw);
        }

        static string EscapeIniPath(string v)
        {
            string s = (v ?? "").Trim();
            while (s.Contains("\\\\")) s = s.Replace("\\\\", "\\");
            return s.Replace("\\", "\\\\");
        }

        [StructLayout(LayoutKind.Sequential)]
        struct MEMORYSTATUSEX
        {
            public uint dwLength;
            public uint dwMemoryLoad;
            public ulong ullTotalPhys;
            public ulong ullAvailPhys;
            public ulong ullTotalPageFile;
            public ulong ullAvailPageFile;
            public ulong ullTotalVirtual;
            public ulong ullAvailVirtual;
            public ulong ullAvailExtendedVirtual;
        }

        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool GlobalMemoryStatusEx(ref MEMORYSTATUSEX lpBuffer);

        static string RecommendedWslMemory()
        {
            try
            {
                MEMORYSTATUSEX ms = new MEMORYSTATUSEX();
                ms.dwLength = (uint)Marshal.SizeOf(typeof(MEMORYSTATUSEX));
                if (GlobalMemoryStatusEx(ref ms) && ms.ullTotalPhys > 0)
                {
                    ulong totalGb = (ms.ullTotalPhys + 512UL * 1024UL * 1024UL) / (1024UL * 1024UL * 1024UL);
                    if (totalGb >= 15) return "8GB";
                    long half = (long)(totalGb / 2);
                    if (half < 2) half = 2;
                    if (half > 8) half = 8;
                    return half + "GB";
                }
            }
            catch { }
            return "8GB";
        }

        static bool MergeWslConfig(string path, string kernelPath, string installDir, out string backupPath)
        {
            backupPath = "";
            string kernelIni = EscapeIniPath(kernelPath);
            string wslMemory = RecommendedWslMemory();
            string orig = ReadWslConfig(path);
            string[] rawLines = orig.Length == 0 ? new string[0] : orig.Replace("\r\n", "\n").Replace("\r", "\n").Split('\n');
            List<string> lines = new List<string>();
            for (int i = 0; i < rawLines.Length; i++)
            {
                if (i == rawLines.Length - 1 && rawLines[i].Length == 0) continue;
                lines.Add(rawLines[i]);
            }
            string section = "";
            bool foundSection = false;
            bool setKernel = false, setNested = false, setMemory = false, setSwap = false;
            List<string> outp = new List<string>();
            for (int idx = 0; idx < lines.Count; idx++)
            {
                string line = lines[idx];
                string trimmed = line.Trim();
                if (trimmed.StartsWith("[") && trimmed.EndsWith("]"))
                {
                    if (section == "wsl2" && (!setKernel || !setNested || !setMemory || !setSwap))
                    {
                        if (!setKernel) { outp.Add("kernel=" + kernelIni); setKernel = true; }
                        if (!setNested) { outp.Add("nestedVirtualization=true"); setNested = true; }
                        if (!setMemory) { outp.Add("memory=" + wslMemory); setMemory = true; }
                        if (!setSwap) { outp.Add("swap=0"); setSwap = true; }
                    }
                    section = trimmed.Substring(1, trimmed.Length - 2).Trim().ToLowerInvariant();
                    if (section == "wsl2") foundSection = true;
                    outp.Add(line);
                    continue;
                }
                if (section == "wsl2" && trimmed.Length > 0 && !trimmed.StartsWith("#") && !trimmed.StartsWith(";"))
                {
                    int eq = line.IndexOf('=');
                    if (eq > 0)
                    {
                        string key = line.Substring(0, eq).Trim().ToLowerInvariant();
                        if (key == "kernel")
                        {
                            outp.Add("kernel=" + kernelIni);
                            setKernel = true;
                            continue;
                        }
                        if (key == "nestedvirtualization")
                        {
                            outp.Add("nestedVirtualization=true");
                            setNested = true;
                            continue;
                        }
                        if (key == "memory")
                        {
                            outp.Add("memory=" + wslMemory);
                            setMemory = true;
                            continue;
                        }
                        if (key == "swap")
                        {
                            outp.Add("swap=0");
                            setSwap = true;
                            continue;
                        }
                    }
                }
                outp.Add(line);
            }
            if (section == "wsl2")
            {
                if (!setKernel) { outp.Add("kernel=" + kernelIni); setKernel = true; }
                if (!setNested) { outp.Add("nestedVirtualization=true"); setNested = true; }
                if (!setMemory) { outp.Add("memory=" + wslMemory); setMemory = true; }
                if (!setSwap) { outp.Add("swap=0"); setSwap = true; }
            }
            if (!foundSection)
            {
                if (outp.Count > 0 && outp[outp.Count - 1].Trim().Length > 0) outp.Add("");
                outp.Add("[wsl2]");
                outp.Add("kernel=" + kernelIni);
                outp.Add("nestedVirtualization=true");
                outp.Add("memory=" + wslMemory);
                outp.Add("swap=0");
            }
            string newText = String.Join("\r\n", outp.ToArray()) + "\r\n";
            string oldNorm = orig.Replace("\r\n", "\n").TrimEnd('\n');
            string newNorm = newText.Replace("\r\n", "\n").TrimEnd('\n');
            if (oldNorm == newNorm) return false;
            if (File.Exists(path))
            {
                string backupDir = Path.Combine(installDir, "backups");
                Directory.CreateDirectory(backupDir);
                backupPath = Path.Combine(backupDir, "wslconfig." + DateTime.Now.ToString("yyyyMMdd-HHmmss") + ".bak");
                File.Copy(path, backupPath, true);
            }
            File.WriteAllText(path, newText, new UTF8Encoding(false));
            return true;
        }

        static void WriteInsideScript(string path)
        {
            string script = "#!/bin/bash\n" +
                "set -u\n" +
                "case \"$1\" in\n" +
                "extract-backend)\n" +
                "  mkdir -p /opt/ensp-clone\n" +
                "  tar -xf \"$2\" -C /opt/ensp-clone || exit 1\n" +
                "  chmod +x /opt/ensp-clone/scripts/*.sh 2>/dev/null || true\n" +
                "  rm -f \"$2\"\n" +
                "  test -x /opt/ensp-clone/.venv/bin/python3 || exit 2\n" +
                "  test -f /opt/ensp-clone/app/main.py || exit 3\n" +
                "  echo BACKEND_EXTRACTED\n" +
                "  ;;\n" +
                "start-docker)\n" +
                "  if ! pgrep -x dockerd >/dev/null 2>&1; then\n" +
                "    setsid nohup dockerd --bridge=none --iptables=false --ip6tables=false >/var/log/dockerd.log 2>&1 </dev/null &\n" +
                "  fi\n" +
                "  for i in $(seq 1 60); do\n" +
                "    if [ -S /var/run/docker.sock ] && docker info >/dev/null 2>&1; then echo DOCKER_OK; exit 0; fi\n" +
                "    sleep 1\n" +
                "  done\n" +
                "  echo DOCKER_FAIL; tail -20 /var/log/dockerd.log 2>/dev/null; exit 1\n" +
                "  ;;\n" +
                "import-image)\n" +
                "  docker load -i \"$2\" || exit 1\n" +
                "  ;;\n" +
                "stop-docker)\n" +
                "  pkill -x dockerd 2>/dev/null || true\n" +
                "  ;;\n" +
                "check-images)\n" +
                "  missing=\"\"\n" +
                "  for tag in localhost/ensp-cloud:1.0.0 localhost/ensp-euleros-base:1.0.0 localhost/ensp-lite:Lite-25.101.001-x86_64 localhost/ensp-pc-sta:fixed localhost/ensp-pc:1.0.0 localhost/ensp-svrp:1.0.0; do\n" +
                "    docker image inspect \"$tag\" >/dev/null 2>&1 || missing=\"$missing $tag\"\n" +
                "  done\n" +
                "  if [ -n \"$missing\" ]; then echo \"MISSING_IMAGES=$missing\"; exit 1; fi\n" +
                "  echo IMAGES_OK\n" +
                "  ;;\n" +
                "check)\n" +
                "  echo KERNEL=$(uname -r)\n" +
                "  echo KVM=$(test -e /dev/kvm && echo yes || echo no)\n" +
                "  echo TUN=$(test -e /dev/net/tun && echo yes || echo no)\n" +
                "  echo CPU_VIRT=$(grep -m1 -Eq '^flags.*[[:space:]](vmx|svm)([[:space:]]|$)' /proc/cpuinfo 2>/dev/null && echo yes || echo no)\n" +
                "  echo KVM_CONFIG=$( (zcat /proc/config.gz 2>/dev/null || cat /boot/config-$(uname -r) 2>/dev/null) | grep -m1 '^CONFIG_KVM=' | cut -d= -f2 )\n" +
                "  echo TIPC_CONFIG=$( (zcat /proc/config.gz 2>/dev/null || cat /boot/config-$(uname -r) 2>/dev/null) | grep -m1 '^CONFIG_TIPC=' | cut -d= -f2 )\n" +
                "  echo TIPC=$(python3 -c \"import socket;s=socket.socket(30,5);s.bind((2,1888,1,0));print('ok')\" 2>/dev/null || echo no)\n" +
                "  echo QEMU=$(command -v qemu-system-x86_64 || echo no)\n" +
                "  echo DOCKERD=$(command -v dockerd || echo no)\n" +
                "  echo BACKEND=$(test -f /opt/ensp-clone/app/main.py && echo yes || echo no)\n" +
                "  ;;\n" +
                "esac\n";
            File.WriteAllText(path, script, new UTF8Encoding(false));
        }

        static void CreateShortcut(string lnkPath, string target, string workDir)
        {
            try
            {
                IShellLinkW link = (IShellLinkW)new ShellLinkCom();
                link.SetPath(target);
                link.SetWorkingDirectory(workDir);
                link.SetDescription("eNSP 克隆");
                ((IPersistFile)link).Save(lnkPath, false);
                Log("已创建快捷方式: " + lnkPath);
                return;
            }
            catch (Exception ex)
            {
                Log("原生快捷方式创建失败，尝试 WScript.Shell: " + FlattenException(ex));
            }
            try
            {
                Type t = Type.GetTypeFromProgID("WScript.Shell");
                if (t == null) { Log("创建快捷方式失败（可手动打开程序）: WScript.Shell 未注册"); return; }
                object shell = Activator.CreateInstance(t);
                object sc = t.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { lnkPath });
                Type sct = sc.GetType();
                sct.InvokeMember("TargetPath", BindingFlags.SetProperty, null, sc, new object[] { target });
                sct.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, sc, new object[] { workDir });
                sct.InvokeMember("Description", BindingFlags.SetProperty, null, sc, new object[] { "eNSP 克隆" });
                sct.InvokeMember("Save", BindingFlags.InvokeMethod, null, sc, null);
                Log("已创建快捷方式: " + lnkPath);
            }
            catch (Exception ex)
            {
                Log("创建快捷方式失败（可手动打开程序）: " + FlattenException(ex));
            }
        }

        static string FlattenException(Exception ex)
        {
            StringBuilder sb = new StringBuilder();
            for (Exception e = ex; e != null; e = e.InnerException)
            {
                if (sb.Length > 0) sb.Append(" <- ");
                sb.Append(e.GetType().Name).Append(": ").Append(e.Message);
            }
            return sb.ToString();
        }


        // ===== 阶段 1：分层预检与明确错误处理 =====

        static byte[] ReadAllBytesFromStream(Stream s)
        {
            using (MemoryStream ms = new MemoryStream())
            {
                byte[] buf = new byte[65536];
                int n;
                while ((n = s.Read(buf, 0, buf.Length)) > 0) ms.Write(buf, 0, n);
                return ms.ToArray();
            }
        }

        static string DecodeWslBytes(byte[] data)
        {
            if (data == null || data.Length == 0) return "";
            int zeros = 0;
            for (int i = 0; i < data.Length; i++) if (data[i] == 0) zeros++;
            string text;
            if (zeros > Math.Max(1, data.Length / 8)) text = Encoding.Unicode.GetString(data);
            else text = Encoding.UTF8.GetString(data);
            return text.Replace("\0", "").Replace("\uFEFF", "").Replace("\r\n", "\n").Replace("\r", "\n");
        }

        static void RunRaw(string file, string args, int timeoutMs, out int code, out string stdout, out string stderr)
        {
            code = 127; stdout = ""; stderr = "";
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = file;
                psi.Arguments = args;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                Process p = new Process();
                p.StartInfo = psi;
                byte[] ob = null;
                byte[] eb = null;
                Thread t1 = new Thread(delegate() { try { ob = ReadAllBytesFromStream(p.StandardOutput.BaseStream); } catch { } });
                Thread t2 = new Thread(delegate() { try { eb = ReadAllBytesFromStream(p.StandardError.BaseStream); } catch { } });
                p.Start();
                t1.Start(); t2.Start();
                if (timeoutMs > 0 && !p.WaitForExit(timeoutMs))
                {
                    try { p.Kill(); } catch { }
                    try { p.WaitForExit(3000); } catch { }
                    stderr = "命令超时: " + file + " " + args;
                    code = 124;
                }
                else
                {
                    p.WaitForExit();
                    code = p.ExitCode;
                }
                t1.Join(2000); t2.Join(2000);
                stdout = DecodeWslBytes(ob);
                if (stderr.Length == 0 || code != 124) stderr = DecodeWslBytes(eb);
            }
            catch (Exception ex)
            {
                code = 127;
                stderr = ex.Message;
            }
        }

        static string GetWindowsBuild()
        {
            try
            {
                using (RegistryKey k = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows NT\CurrentVersion"))
                {
                    if (k != null)
                    {
                        object v = k.GetValue("CurrentBuildNumber");
                        if (v != null) return Convert.ToString(v);
                    }
                }
            }
            catch { }
            return "";
        }

        static bool IsRebootPending()
        {
            try
            {
                using (RegistryKey k = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending"))
                    if (k != null) return true;
                using (RegistryKey k = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired"))
                    if (k != null) return true;
                using (RegistryKey k = Registry.LocalMachine.OpenSubKey(@"SYSTEM\CurrentControlSet\Control\Session Manager"))
                {
                    if (k != null)
                    {
                        object v = k.GetValue("PendingFileRenameOperations");
                        if (v != null) return true;
                    }
                }
            }
            catch { }
            return false;
        }

        static string QueryVmcomputeService()
        {
            int code; string o, e;
            RunRaw("sc.exe", "query vmcompute", 8000, out code, out o, out e);
            if (code != 0) return "MISSING";
            Match m = Regex.Match(o, @"STATE\s*:\s*\d+\s+(\w+)");
            return m.Success ? m.Groups[1].Value.ToUpperInvariant() : "UNKNOWN";
        }

        static void ProbeWmiVirtualization(out bool hypervisor, out bool firmware, out bool slat, out string raw)
        {
            hypervisor = false; firmware = false; slat = false; raw = "";
            string ps = "$cs=Get-CimInstance Win32_ComputerSystem -ErrorAction SilentlyContinue; " +
                "$p=Get-CimInstance Win32_Processor -ErrorAction SilentlyContinue | Select-Object -First 1; " +
                "Write-Output ('HYPERVISOR=' + [string]$cs.HypervisorPresent); " +
                "Write-Output ('FIRMWARE=' + [string]$p.VirtualizationFirmwareEnabled); " +
                "Write-Output ('SLAT=' + [string]$p.SecondLevelAddressTranslationExtensions)";
            int code; string o, e;
            RunRaw("powershell.exe", "-NoProfile -Command " + QuoteArg(ps), 60000, out code, out o, out e);
            raw = (o + (e.Length > 0 ? "\n" + e : "")).Trim();
            foreach (string line in o.Split('\n'))
            {
                int eq = line.IndexOf('=');
                if (eq <= 0) continue;
                string k = line.Substring(0, eq).Trim().ToLowerInvariant();
                string v = line.Substring(eq + 1).Trim().ToLowerInvariant();
                bool b = (v == "true");
                if (k == "hypervisor") hypervisor = b;
                else if (k == "firmware") firmware = b;
                else if (k == "slat") slat = b;
            }
        }

        // 检查微软官方 WSL MSI/Store 包是否已安装（全新 Windows 上 System32\wsl.exe 只是存根，直接调用可能长时间无响应）
        static bool IsWslPackageInstalled()
        {
            try
            {
                string[] roots = new string[] {
                    @"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                    @"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"
                };
                foreach (string root in roots)
                {
                    using (RegistryKey baseKey = Registry.LocalMachine.OpenSubKey(root))
                    {
                        if (baseKey == null) continue;
                        foreach (string sub in baseKey.GetSubKeyNames())
                        {
                            try
                            {
                                using (RegistryKey k = baseKey.OpenSubKey(sub))
                                {
                                    if (k == null) continue;
                                    string name = Convert.ToString(k.GetValue("DisplayName")) ?? "";
                                    string ver = Convert.ToString(k.GetValue("DisplayVersion")) ?? "";
                                    if (ver.Length > 0 && name.IndexOf("Windows Subsystem for Linux", StringComparison.OrdinalIgnoreCase) >= 0) return true;
                                }
                            }
                            catch { }
                        }
                    }
                }
            }
            catch { }
            return false;
        }

        static string FindWslExe()
        {
            string sys = Path.Combine(Environment.SystemDirectory, "wsl.exe");
            if (File.Exists(sys)) return sys;
            string sysroot = Environment.GetEnvironmentVariable("SystemRoot") ?? @"C:\Windows";
            string alt = Path.Combine(sysroot, "System32", "wsl.exe");
            if (File.Exists(alt)) return alt;
            return "";
        }

        static bool GetWslRaw(string args, int timeoutMs, out int code, out string stdout, out string stderr)
        {
            string exe = FindWslExe();
            if (exe.Length == 0) { code = 127; stdout = ""; stderr = "wsl.exe not found"; return false; }
            RunRaw(exe, args, timeoutMs, out code, out stdout, out stderr);
            return code == 0;
        }

        static bool GetWslVersion(out string version, out string raw)
        {
            version = ""; raw = "";
            int code; string o, e;
            if (!GetWslRaw("--version", 30000, out code, out o, out e)) { raw = (o + "\n" + e).Trim(); return false; }
            raw = o.Trim();
            Match m = Regex.Match(o, @"(\d+)\.(\d+)\.(\d+)");
            if (!m.Success) return false;
            version = m.Value;
            return true;
        }

        static List<string> GetDistroList(out int rc, out string stdout, out string stderr)
        {
            List<string> list = new List<string>();
            if (!GetWslRaw("-l -q", 60000, out rc, out stdout, out stderr)) return list;
            foreach (string line in stdout.Split('\n'))
            {
                string name = line.Trim().Trim('\uFEFF');
                if (name.Length > 0) list.Add(name);
            }
            return list;
        }

        static bool DistroExists(string name)
        {
            int rc; string o, e;
            List<string> list = GetDistroList(out rc, out o, out e);
            if (rc != 0) return false;
            foreach (string n in list) if (String.Equals(n, name, StringComparison.OrdinalIgnoreCase)) return true;
            return false;
        }

        static string DiagText(string code, string title, string message, string action, string details)
        {
            StringBuilder sb = new StringBuilder();
            sb.Append("[" + code + "] " + title + "\n");
            if (!String.IsNullOrEmpty(message)) sb.Append("原因: " + message + "\n");
            if (!String.IsNullOrEmpty(action)) sb.Append("处理: " + action + "\n");
            if (!String.IsNullOrEmpty(details)) sb.Append("详情: " + details + "\n");
            return sb.ToString().TrimEnd();
        }

        static void LogDiag(string level, string code, string title, string message, string action, string details)
        {
            Log("[" + level + " " + code + "] " + title);
            if (!String.IsNullOrEmpty(message)) Log("原因: " + message);
            if (!String.IsNullOrEmpty(action)) Log("处理: " + action);
            if (!String.IsNullOrEmpty(details)) Log("详情: " + details);
        }

        static Dictionary<string, string> ParseKeyValues(string text)
        {
            Dictionary<string, string> d = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (string raw in (text ?? "").Split('\n'))
            {
                int eq = raw.IndexOf('=');
                if (eq > 0) d[raw.Substring(0, eq).Trim()] = raw.Substring(eq + 1).Trim();
            }
            return d;
        }

        static string Kv(Dictionary<string, string> d, string key)
        {
            string v;
            return d.TryGetValue(key, out v) ? v : "";
        }

        static bool IsAdministrator()
        {
            try
            {
                WindowsIdentity id = WindowsIdentity.GetCurrent();
                WindowsPrincipal pr = new WindowsPrincipal(id);
                return pr.IsInRole(WindowsBuiltInRole.Administrator);
            }
            catch { return false; }
        }

        class ElevationExitException : Exception
        {
            public int Code;
            public ElevationExitException(int code) : base("elevated installer exited with code " + code) { Code = code; }
        }

        static void RelaunchElevated(string[] originalArgs)
        {
            string exe = Assembly.GetExecutingAssembly().Location;
            StringBuilder ab = new StringBuilder();
            foreach (string a in originalArgs)
            {
                if (a == "--resume" || a == "--elevated") continue;
                if (ab.Length > 0) ab.Append(' ');
                ab.Append(QuoteArg(a));
            }
            ab.Append(" --resume --elevated");
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(exe, ab.ToString());
                psi.UseShellExecute = true;
                psi.Verb = "runas";
                Log("正在请求管理员权限（UAC）执行 WSL/Windows 功能准备...");
                Process p = Process.Start(psi);
                if (p == null) throw new Exception("无法启动提权后的安装器");
                p.WaitForExit();
                throw new ElevationExitException(p.ExitCode);
            }
            catch (ElevationExitException) { throw; }
            catch (Exception ex)
            {
                LogDiag("错误", "E-ELEVATION-CANCELLED", "未获得管理员权限",
                    "自动准备 WSL 或 Windows 可选功能需要管理员权限，提权被取消或失败。",
                    "请允许 UAC 提权，或由管理员先启用虚拟机平台并安装随包 WSL MSI 后重试。",
                    ex.Message);
                throw new ElevationExitException(1);
            }
        }

        // Win32_OptionalFeature.InstallState: 1=Enabled, 2=Disabled, 3=Absent, -1=未知
        static int QueryOptionalFeatureState(string name)
        {
            try
            {
                int code; string o, e;
                string cmd = "-NoProfile -ExecutionPolicy Bypass -Command \"(Get-CimInstance -ClassName Win32_OptionalFeature -Filter 'Name=''" + name + "''').InstallState\"";
                RunRaw("powershell.exe", cmd, 30000, out code, out o, out e);
                if (code != 0) return -1;
                string s = (o ?? "").Trim().Split('\n')[0].Trim();
                int v;
                if (Int32.TryParse(s, out v)) return v;
            }
            catch { }
            return -1;
        }

        static bool EnableVmPlatform(string installDir, out bool rebootRequired, out string detail)
        {
            rebootRequired = false; detail = "";
            if (!IsAdministrator()) { detail = "not administrator"; return false; }
            StringBuilder sb = new StringBuilder();
            string[] features = new string[] { "VirtualMachinePlatform", "Microsoft-Windows-Subsystem-Linux" };
            foreach (string feature in features)
            {
                int code; string o, e;
                RunRaw("dism.exe", "/online /enable-feature /featurename:" + feature + " /all /norestart", 900000, out code, out o, out e);
                sb.Append("dism " + feature + " rc=" + code + " out=" + (o ?? "").Trim().Replace("\n", " | ") + " err=" + (e ?? "").Trim().Replace("\n", " | ") + " || ");
                if (code == 3010) rebootRequired = true;
                else if (code != 0) { detail = sb.ToString(); if (detail.Length > 1800) detail = detail.Substring(0, 1800) + "..."; return false; }
            }
            detail = sb.ToString();
            if (detail.Length > 1800) detail = detail.Substring(0, 1800) + "...";
            return true;
        }

        static bool InstallWslMsi(string msiPath, string installDir, out bool rebootRequired, out string detail)
        {
            rebootRequired = false; detail = "";
            if (!IsAdministrator()) { detail = "not administrator"; return false; }
            string logsDir = Path.Combine(installDir, "logs");
            Directory.CreateDirectory(logsDir);
            string logFile = Path.Combine(logsDir, "wsl-msi-install.log");
            string args = "/i " + QuoteArg(msiPath) + " /qn /norestart /L*v " + QuoteArg(logFile);
            int code; string o, e;
            RunRaw("msiexec.exe", args, 900000, out code, out o, out e);
            detail = "msiexec rc=" + code + " log=" + logFile + " out=" + (o ?? "").Trim() + " err=" + (e ?? "").Trim();
            if (detail.Length > 1800) detail = detail.Substring(0, 1800) + "...";
            if (code == 0) return true;
            if (code == 3010 || code == 1641) { rebootRequired = true; return true; }
            return false;
        }

        static string PrepareResumeExecutable(string installDir)
        {
            try
            {
                string current = Path.GetFullPath(Assembly.GetExecutingAssembly().Location);
                string stable = Path.GetFullPath(Path.Combine(installDir, "wsl", "eNSP-Clone-Setup-Resume.exe"));
                if (String.Equals(current, stable, StringComparison.OrdinalIgnoreCase)) return stable;
                Directory.CreateDirectory(Path.GetDirectoryName(stable));
                string tmp = stable + ".tmp";
                File.Copy(current, tmp, true);
                if (File.Exists(stable)) File.Delete(stable);
                File.Move(tmp, stable);
                Log("已复制稳定续跑安装器: " + stable + "（原路径被移动或清理后仍可重启续跑）");
                return stable;
            }
            catch (Exception ex)
            {
                Log("警告: 复制稳定续跑安装器失败，将使用当前路径: " + ex.Message);
                return Assembly.GetExecutingAssembly().Location;
            }
        }

        static string BuildResumeCommand(string[] originalArgs, string installDir)
        {
            string exe = PrepareResumeExecutable(installDir);
            StringBuilder ab = new StringBuilder();
            foreach (string a in originalArgs)
            {
                if (a == "--resume" || a == "--elevated" || a == "--preflight") continue;
                if (ab.Length > 0) ab.Append(' ');
                ab.Append(QuoteArg(a));
            }
            ab.Append(" --resume");
            return QuoteArg(exe) + " " + ab.ToString();
        }

        static bool RegisterResumeAfterReboot(string[] originalArgs, string installDir)
        {
            string cmd = BuildResumeCommand(originalArgs, installDir);
            bool written = false;
            try
            {
                using (RegistryKey k = Registry.LocalMachine.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\RunOnce", true))
                {
                    if (k != null) { k.SetValue("EnspCloneResume", cmd); written = true; }
                }
            }
            catch { }
            if (!written)
            {
                try
                {
                    using (RegistryKey k = Registry.CurrentUser.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\RunOnce"))
                    {
                        if (k != null) { k.SetValue("EnspCloneResume", cmd); written = true; }
                    }
                }
                catch { }
            }
            if (written) Log("已注册 Windows 重启后自动续跑安装：RunOnce EnspCloneResume = " + cmd);
            else Log("警告: 无法注册重启后续跑项，请重启后手动重新运行安装包（安装状态已写入日志）。");
            return written;
        }

        static void ClearResumeAfterReboot()
        {
            try
            {
                using (RegistryKey k = Registry.LocalMachine.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\RunOnce", true))
                    if (k != null) k.DeleteValue("EnspCloneResume", false);
            }
            catch { }
            try
            {
                using (RegistryKey k = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\RunOnce", true))
                    if (k != null) k.DeleteValue("EnspCloneResume", false);
            }
            catch { }
        }

        static bool PreflightEnvironment(string installDir, string imagesDir, bool noImages,
            bool checkDisk, bool embeddedImages, bool allowWslRepair, string wslMsiPath,
            string[] originalArgs, out int repairExitCode)
        {
            repairExitCode = 0;
            bool ok = true;
            Log("开始环境预检（阶段 2：分层预检 + 可选自动准备 WSL 环境；不静默升级已有 WSL，.wslconfig 按物理内存适配并备份原配置）");
            if (!Environment.Is64BitOperatingSystem)
            {
                LogDiag("错误", "E-WINDOWS-UNSUPPORTED", "Windows 不是 x64 架构", "产品化版本需要 Windows 11 x64。", "请在 64 位 Windows 11 上运行。", "OSArchitecture=" + Environment.GetEnvironmentVariable("PROCESSOR_ARCHITECTURE"));
                ok = false;
            }
            string buildStr = GetWindowsBuild();
            int build = 0;
            Int32.TryParse(buildStr, out build);
            if (build > 0 && build < 22000)
            {
                LogDiag("错误", "E-WINDOWS-UNSUPPORTED", "Windows 版本低于 Windows 11", "当前内部版本 " + build + " 低于最低要求 22000。", "请在 Windows 11 上运行。", "build=" + build);
                ok = false;
            }
            else if (String.IsNullOrEmpty(buildStr)) Log("Windows build 无法从注册表读取，继续按 x64 环境探测");
            else Log("Windows build=" + buildStr);

            if (checkDisk && !String.IsNullOrEmpty(installDir))
            {
                try
                {
                    string root = Path.GetPathRoot(Path.GetFullPath(installDir));
                    DriveInfo di = new DriveInfo(root);
                    long need = noImages ? MIN_FREE_BYTES_NO_IMAGES : MIN_FREE_BYTES_FULL;
                    if (di.AvailableFreeSpace < need)
                    {
                        LogDiag("错误", "E-DISK-SPACE", "目标磁盘可用空间不足",
                            "安装目录所在磁盘 " + root + " 可用 " + (di.AvailableFreeSpace / 1048576) + " MiB，至少需要 " + (need / 1048576) + " MiB。",
                            "请释放目标磁盘空间后重试。", "installDir=" + installDir);
                        ok = false;
                    }
                    else Log("磁盘空间检查通过: " + root + " 可用 " + (di.AvailableFreeSpace / 1048576) + " MiB");
                }
                catch (Exception ex) { Log("磁盘空间检查跳过（无法读取驱动器信息）: " + ex.Message); }
            }

            if (noImages)
            {
                LogDiag("警告", "W-IMAGES-SKIPPED", "已显式跳过设备镜像导入",
                    "使用了 --no-images，仅适用于开发测试。", "产品交付前必须导入完整设备镜像。", "");
            }
            else if (embeddedImages)
            {
                Log("设备镜像: 使用安装包内嵌的 " + IMAGE_PAYLOAD_NAMES.Length + " 个默认镜像（payload manifest 校验，安装时逐个导入并检查标签）");
            }
            else if (!String.IsNullOrEmpty(imagesDir))
            {
                if (!Directory.Exists(imagesDir))
                {
                    LogDiag("错误", "E-IMAGES-MISSING", "找不到设备镜像目录",
                        "目录不存在: " + imagesDir + "，缺少产品默认设备镜像。",
                        "请使用默认内嵌镜像安装包，或用 --images-dir 指定包含 6 个镜像 tar（含 ensp-pc-sta_fixed.tar）的目录。",
                        "必需镜像: " + String.Join(", ", REQUIRED_IMAGE_TARS));
                    ok = false;
                }
                else
                {
                    List<string> missing = new List<string>();
                    foreach (string name in REQUIRED_IMAGE_TARS)
                        if (!File.Exists(Path.Combine(imagesDir, name))) missing.Add(name);
                    if (missing.Count > 0)
                    {
                        LogDiag("错误", "E-IMAGES-MISSING", "设备镜像目录缺少必需文件",
                            "缺少 " + missing.Count + " 个默认镜像 tar。",
                            "请补齐镜像文件，或使用默认的内嵌完整镜像安装包；不要用缺少 :fixed 的旧导出目录冒充完整镜像。",
                            "目录: " + imagesDir + "；缺失: " + String.Join(", ", missing.ToArray()));
                        ok = false;
                    }
                    else Log("设备镜像文件检查通过: " + imagesDir + "（" + REQUIRED_IMAGE_TARS.Length + " 个必需 tar）");
                }
            }
            else
            {
                LogDiag("错误", "E-IMAGES-MISSING", "没有可用的设备镜像来源",
                    "安装包未包含内嵌镜像条目，且未指定 --images-dir。", "请使用完整的单文件安装包重新构建。", "");
                ok = false;
            }

            // ===== WSL 环境检查与可选自动准备 =====
            string wslExe = FindWslExe();
            string sysroot = Environment.GetEnvironmentVariable("SystemRoot") ?? @"C:\Windows";
            bool vmExe = File.Exists(Path.Combine(sysroot, "System32", "vmcompute.exe"));
            bool lxssDir = Directory.Exists(Path.Combine(sysroot, "System32", "lxss"));
            bool lxcore = File.Exists(Path.Combine(sysroot, "System32", "drivers", "lxcore.sys"));
            string vmState = QueryVmcomputeService();
            bool rebootPending = IsRebootPending();
            int lrc = 127; string lout = "", lerr = "wsl.exe not found";
            List<string> distros = new List<string>();
            bool wslPkgInstalled = IsWslPackageInstalled();
            if (wslPkgInstalled && FindWslExe().Length > 0) distros = GetDistroList(out lrc, out lout, out lerr);
            else if (!wslPkgInstalled) lerr = "WSL MSI package not installed";
            int vmFeatureState = QueryOptionalFeatureState("VirtualMachinePlatform");
            int wslFeatureState = QueryOptionalFeatureState("Microsoft-Windows-Subsystem-Linux");
            Log("组件探测: wsl=" + (wslExe.Length > 0 ? wslExe : "(无)") + " wsl包=" + wslPkgInstalled + " vmcompute=" + vmExe + " lxss=" + lxssDir + " lxcore=" + lxcore + " vmcompute服务=" + vmState + " VirtualMachinePlatform=" + vmFeatureState + " WSL功能=" + wslFeatureState + " rebootPending=" + rebootPending);

            bool featureMissing = (vmFeatureState > 0 && vmFeatureState != 1)
                || (wslFeatureState > 0 && wslFeatureState != 1)
                || !vmExe || !lxcore || vmState == "MISSING";
            bool wslUsable = false;
            string wslVer = "", wslVerRaw = "";
            if (lrc == 0)
            {
                if (GetWslVersion(out wslVer, out wslVerRaw))
                {
                    string[] vp = wslVer.Split('.');
                    int maj = 0; Int32.TryParse(vp.Length > 0 ? vp[0] : "0", out maj);
                    if (maj >= 2) wslUsable = true;
                }
            }
            if (!wslUsable)
            {
                bool virtDisabled = false; string wmiRaw = "";
                if (lrc != 0 && !featureMissing && !rebootPending && wslPkgInstalled)
                {
                    bool hv, fw, slat;
                    ProbeWmiVirtualization(out hv, out fw, out slat, out wmiRaw);
                    string errText = ((lerr ?? "") + " " + (lout ?? "")).ToLowerInvariant();
                    bool wmiProbed = wmiRaw.Contains("HYPERVISOR=") && wmiRaw.Contains("FIRMWARE=") && wmiRaw.Contains("SLAT=");
                    virtDisabled = ((wmiProbed && !hv && !fw && !slat) || errText.Contains("0x80370102") || errText.Contains("virtualization") || errText.Contains("虚拟化"));
                }
                if (virtDisabled)
                {
                    LogDiag("错误", "E-VIRTUALIZATION-DISABLED", "CPU 虚拟化未开启或 WSL VM 无法启动",
                        "Windows 报告硬件虚拟化不可用，WSL2 需要开启虚拟化，无法自动修复。",
                        "请进入 BIOS/UEFI 开启 Intel VT-x/AMD-V（SVM），若在虚拟机内运行请在宿主开启嵌套虚拟化。",
                        "wsl_rc=" + lrc + " wmi=" + wmiRaw.Replace("\n", "; ") + " stderr=" + (lerr ?? "").Trim());
                    ok = false;
                }
                else if (!allowWslRepair)
                {
                    if (wslExe.Length == 0)
                        LogDiag("错误", "E-WSL-NOT-INSTALLED", "找不到 wsl.exe", "未检测到 WSL 命令。", "运行安装器时将使用随包 WSL MSI 自动准备；本预检模式不改系统。", "System32\\wsl.exe 不存在");
                    else if (featureMissing)
                        LogDiag("错误", "E-WSL-FEATURE-DISABLED", "Windows 虚拟机平台/WSL 组件未启用", "缺少虚拟机平台或 WSL 所需的系统组件/服务。", "运行安装器时将请求管理员启用并可能要求重启；本预检模式不改系统。", "vmcompute.exe=" + vmExe + " lxcore.sys=" + lxcore + " vmcompute服务=" + vmState);
                    else if (rebootPending)
                        LogDiag("错误", "E-REBOOT-PENDING", "Windows 正在等待重启", "检测到功能启用或系统更新挂起，当前 WSL 不可用。", "请保存工作并重启 Windows 后重新运行安装器。", "RebootPending 键或 PendingFileRenameOperations 存在");
                    else if (lrc == 0)
                        LogDiag("错误", "E-WSL-VERSION-UNSUPPORTED", "WSL 版本不受支持", "当前 WSL 版本 " + wslVer + " 低于 2.x 或无法读取版本。", "运行安装器时将使用随包 WSL MSI 更新；本预检模式不改系统。", wslVerRaw);
                    else
                        LogDiag("错误", "E-WSL-UNAVAILABLE", "WSL 当前不可用", "wsl 命令执行失败，且暂时无法归因到单一原因。", "运行安装器时会尝试使用随包 WSL MSI 并请求管理员权限；本预检模式不改系统。", "wsl_rc=" + lrc + " stderr=" + (lerr ?? "").Trim() + " stdout=" + (lout ?? "").Trim());
                    ok = false;
                }
                else
                {
                    if (String.IsNullOrEmpty(wslMsiPath) || !File.Exists(wslMsiPath))
                    {
                        LogDiag("错误", "E-WSL-INSTALL-FILE-MISSING", "安装包缺少 WSL MSI", "无法执行 WSL 自动安装/更新。", "请使用包含微软官方 WSL MSI 的完整安装包重新构建。", "wslMsiPath=" + (wslMsiPath ?? "(空)"));
                        return false;
                    }
                    if (!IsAdministrator())
                    {
                        Log("自动准备 WSL/Windows 功能需要管理员权限，正在请求 UAC 提权...");
                        RelaunchElevated(originalArgs);
                        return false;
                    }
                    if (rebootPending)
                    {
                        RegisterResumeAfterReboot(originalArgs, installDir);
                        Log("检测到 Windows 挂起重启；已注册重启后续跑。请重启 Windows，安装器会自动继续。");
                        repairExitCode = 3010;
                        return false;
                    }
                    if (featureMissing)
                    {
                        Log("[自动准备] 启用 Windows 虚拟机平台（管理员）...");
                        bool rr = false; string det = "";
                        if (!EnableVmPlatform(installDir, out rr, out det))
                        {
                            LogDiag("错误", "E-WSL-FEATURE-ENABLE-FAILED", "启用虚拟机平台失败", "无法启用 VirtualMachinePlatform 功能。", "请查看详情和 Windows 功能日志，或手动以管理员启用后重试。", det);
                            return false;
                        }
                        Log("启用 VirtualMachinePlatform: " + det);
                        if (rr)
                        {
                            RegisterResumeAfterReboot(originalArgs, installDir);
                            Log("Windows 要求重启后完成虚拟机平台启用；已注册重启后续跑。请重启 Windows。");
                            repairExitCode = 3010;
                            return false;
                        }
                        vmExe = File.Exists(Path.Combine(sysroot, "System32", "vmcompute.exe"));
                        lxcore = File.Exists(Path.Combine(sysroot, "System32", "drivers", "lxcore.sys"));
                        vmState = QueryVmcomputeService();
                        vmFeatureState = QueryOptionalFeatureState("VirtualMachinePlatform");
                        wslFeatureState = QueryOptionalFeatureState("Microsoft-Windows-Subsystem-Linux");
                        featureMissing = (vmFeatureState > 0 && vmFeatureState != 1)
                            || (wslFeatureState > 0 && wslFeatureState != 1)
                            || !vmExe || !lxcore || vmState == "MISSING";
                    }
                    if (!IsWslPackageInstalled() || FindWslExe().Length == 0 || lrc != 0 || !wslUsable)
                    {
                        Log("[自动准备] 安装随包 WSL MSI: " + wslMsiPath);
                        bool rr = false; string det = "";
                        if (!InstallWslMsi(wslMsiPath, installDir, out rr, out det))
                        {
                            LogDiag("错误", "E-WSL-INSTALL-FAILED", "WSL MSI 安装失败", "随包 WSL MSI 未能安装成功。", "请查看安装日志 logs\\wsl-msi-install.log 与详情，处理后重试。", det);
                            return false;
                        }
                        Log("WSL MSI 安装: " + det);
                        if (rr)
                        {
                            RegisterResumeAfterReboot(originalArgs, installDir);
                            Log("WSL 安装需要重启 Windows；已注册重启后续跑。请重启 Windows。");
                            repairExitCode = 3010;
                            return false;
                        }
                    }
                    wslUsable = false; wslVer = "";
                    for (int attempt = 0; attempt < 3; attempt++)
                    {
                        lrc = 0; lout = ""; lerr = "";
                        distros = new List<string>();
                        if (FindWslExe().Length > 0) distros = GetDistroList(out lrc, out lout, out lerr);
                        else lrc = 127;
                        wslVer = ""; wslVerRaw = "";
                        if (lrc == 0 && GetWslVersion(out wslVer, out wslVerRaw))
                        {
                            string[] vp = wslVer.Split('.');
                            int maj = 0; Int32.TryParse(vp.Length > 0 ? vp[0] : "0", out maj);
                            if (maj >= 2) { wslUsable = true; break; }
                        }
                        if (attempt < 2) Thread.Sleep(3000);
                    }
                    if (!wslUsable)
                    {
                        if (IsRebootPending())
                        {
                            RegisterResumeAfterReboot(originalArgs, installDir);
                            Log("WSL 自动准备后系统仍挂起重启；已注册重启后续跑。请重启 Windows。");
                            repairExitCode = 3010;
                            return false;
                        }
                        LogDiag("错误", "E-WSL-UNAVAILABLE", "WSL 自动准备后仍不可用", "安装随包组件后 WSL 仍未能启动。", "请重启 Windows 后重新运行安装包；若仍失败，请查看 logs\\wsl-msi-install.log 和诊断详情。", "wsl_rc=" + lrc + " version=" + wslVer + " stderr=" + (lerr ?? "").Trim() + " stdout=" + (lout ?? "").Trim());
                        return false;
                    }
                    Log("WSL 自动准备完成: version=" + wslVer);
                }
            }
            if (wslUsable)
            {
                Log("WSL 版本=" + wslVer + "；已有发行版: " + (distros.Count > 0 ? String.Join(", ", distros.ToArray()) : "(无)"));
            }
            if (!ok) Log("环境预检存在阻断项，请按上面错误代码处理。");
            else Log("环境预检通过。");
            return ok && repairExitCode == 0;
        }

        // ===== 阶段 4：状态文件、Windows 卸载入口、安全卸载与升级回滚 =====

        static string StateGet(Dictionary<string, string> kv, string key, string defVal)
        {
            string v;
            if (kv != null && kv.TryGetValue(key, out v) && v != null && v.Length > 0) return v;
            return defVal;
        }

        static void WriteInstallState(string path, Dictionary<string, string> kv)
        {
            List<string> lines = new List<string>();
            foreach (KeyValuePair<string, string> pair in kv) lines.Add(pair.Key + "=" + (pair.Value ?? ""));
            string dir = Path.GetDirectoryName(path);
            if (!String.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
            File.WriteAllText(path, String.Join("\r\n", lines.ToArray()) + "\r\n", new UTF8Encoding(false));
        }

        static void WriteUninstallGui(string path)
        {
            byte[] raw = Convert.FromBase64String(UNINSTALL_GUI_B64);
            string text = Encoding.UTF8.GetString(raw);
            File.WriteAllText(path, text, new UTF8Encoding(true));
        }

        static void RegisterUninstallEntry(string installDir, string appExe, string uninstallerExe, string ps1Path, string stateFile)
        {
            try
            {
                using (RegistryKey k = Registry.CurrentUser.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\eNSP-Clone"))
                {
                    k.SetValue("DisplayName", "eNSP 克隆");
                    k.SetValue("DisplayVersion", VERSION);
                    k.SetValue("Publisher", "eNSP Clone");
                    k.SetValue("InstallLocation", installDir);
                    k.SetValue("DisplayIcon", appExe);
                    string uninstallCmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File " + QuoteArg(ps1Path) + " -StateFile " + QuoteArg(stateFile);
                    k.SetValue("UninstallString", uninstallCmd);
                    k.SetValue("QuietUninstallString", QuoteArg(uninstallerExe) + " --uninstall --yes --state-file=" + QuoteArg(stateFile));
                    k.SetValue("NoModify", 1, RegistryValueKind.DWord);
                    k.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                }
                Log("已注册 Windows 卸载入口: HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\eNSP-Clone（设置 → 应用 → 已安装的应用）");
            }
            catch (Exception ex)
            {
                Log("警告: 注册 Windows 卸载入口失败: " + ex.Message);
            }
        }

        static void UnregisterUninstallEntry()
        {
            try
            {
                Registry.CurrentUser.DeleteSubKeyTree(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\eNSP-Clone", false);
                Log("已移除 Windows 卸载入口注册项");
            }
            catch (Exception ex)
            {
                Log("移除卸载入口注册项失败: " + ex.Message);
            }
        }

        static bool TryDeleteFile(string path, bool logFail = true)
        {
            if (String.IsNullOrEmpty(path)) return true;
            try
            {
                if (!File.Exists(path)) return true;
                File.SetAttributes(path, FileAttributes.Normal);
                File.Delete(path);
                return true;
            }
            catch (Exception ex)
            {
                if (logFail) Log("无法删除（可能被占用）: " + path + " (" + ex.Message + ")");
                return false;
            }
        }

        static bool TryDeleteDir(string path, bool logFail = true)
        {
            if (String.IsNullOrEmpty(path)) return true;
            try
            {
                if (!Directory.Exists(path)) return true;
                Directory.Delete(path, true);
                return true;
            }
            catch (Exception ex)
            {
                if (logFail) Log("无法删除目录: " + path + " (" + ex.Message + ")");
                return false;
            }
        }

        static int CountFiles(string dir)
        {
            try { return Directory.Exists(dir) ? Directory.GetFiles(dir, "*", SearchOption.AllDirectories).Length : 0; }
            catch { return 0; }
        }

        static void CopyDirRecursive(string src, string dst)
        {
            Directory.CreateDirectory(dst);
            foreach (string file in Directory.GetFiles(src))
                File.Copy(file, Path.Combine(dst, Path.GetFileName(file)), true);
            foreach (string sub in Directory.GetDirectories(src))
                CopyDirRecursive(sub, Path.Combine(dst, Path.GetFileName(sub)));
        }

        static string BackupUserData(string userDataDir, string backupDir)
        {
            Directory.CreateDirectory(backupDir);
            List<string> done = new List<string>();
            foreach (string name in new string[] { "labs", "captures" })
            {
                string src = Path.Combine(userDataDir, name);
                if (Directory.Exists(src))
                {
                    string dst = Path.Combine(backupDir, name);
                    CopyDirRecursive(src, dst);
                    done.Add(name + "(" + CountFiles(dst) + " files)");
                }
            }
            string settings = Path.Combine(userDataDir, "settings.json");
            if (File.Exists(settings))
            {
                File.Copy(settings, Path.Combine(backupDir, "settings.json"), true);
                done.Add("settings.json");
            }
            string manifest = "eNSP Clone 用户数据备份\r\n时间: " + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "\r\n来源: " + userDataDir + "\r\n内容: " + String.Join(", ", done.ToArray()) + "\r\n";
            File.WriteAllText(Path.Combine(backupDir, "backup-manifest.txt"), manifest, new UTF8Encoding(false));
            return String.Join(", ", done.ToArray());
        }

        static void ScheduleSelfDelete(string path)
        {
            try
            {
                string cmd = "/c ping -n 3 127.0.0.1 >nul & del /f /q " + QuoteArg(path) + " 2>nul";
                // 卸载器自删除后再清理它占用的空父目录（rd 不带 /s，只删空目录，遇到用户数据等非空目录会安全失败）
                string appDir = Path.GetDirectoryName(path);
                string installDir = String.IsNullOrEmpty(appDir) ? "" : Path.GetDirectoryName(appDir);
                string wslDir = String.IsNullOrEmpty(installDir) ? "" : Path.Combine(installDir, "wsl");
                string tempDir = String.IsNullOrEmpty(installDir) ? "" : Path.Combine(installDir, "temp");
                if (!String.IsNullOrEmpty(appDir)) cmd += " & rd " + QuoteArg(appDir) + " 2>nul";
                if (!String.IsNullOrEmpty(wslDir)) cmd += " & rd " + QuoteArg(wslDir) + " 2>nul";
                if (!String.IsNullOrEmpty(tempDir)) cmd += " & rd " + QuoteArg(tempDir) + " 2>nul";
                if (!String.IsNullOrEmpty(installDir)) cmd += " & rd " + QuoteArg(installDir) + " 2>nul";
                ProcessStartInfo psi = new ProcessStartInfo("cmd.exe", cmd);
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WindowStyle = ProcessWindowStyle.Hidden;
                Process.Start(psi);
                Log("已安排卸载器在退出后自删除并清理空目录: " + path);
            }
            catch (Exception ex) { Log("安排自删除失败: " + ex.Message); }
        }

        static int DoUninstall(string installDirArg, bool installDirSet, string distroArg, bool distroSet,
            string stateFileArg, string backupDir, bool deleteUserData, bool restoreWslConfig,
            string userDataDirArg, bool userDataDirSet, string wslconfigArg, bool wslconfigSet)
        {
            string installDir = Path.GetFullPath(installDirArg);
            string stateFile = stateFileArg;
            // 已安装的卸载器位于 <安装目录>\app\eNSP-Clone-Uninstall.exe：
            // 未显式指定 --install-dir/--state-file 时优先按自身位置定位安装目录，
            // 避免自定义安装目录被误当成默认目录（默认 D:\ensp 或 LocalAppData）。
            if (!installDirSet && String.IsNullOrEmpty(stateFile))
            {
                try
                {
                    string selfExePath = Assembly.GetExecutingAssembly().Location;
                    string exeDir = Path.GetDirectoryName(Path.GetFullPath(selfExePath));
                    if (!String.IsNullOrEmpty(exeDir) && String.Equals(Path.GetFileName(exeDir), "app", StringComparison.OrdinalIgnoreCase))
                    {
                        string candRoot = Path.GetDirectoryName(exeDir);
                        string candState = String.IsNullOrEmpty(candRoot) ? "" : Path.Combine(candRoot, "wsl", "install-state.ini");
                        if (!String.IsNullOrEmpty(candState) && File.Exists(candState))
                        {
                            installDir = Path.GetFullPath(candRoot);
                            stateFile = candState;
                        }
                    }
                }
                catch { }
            }
            if (String.IsNullOrEmpty(stateFile)) stateFile = Path.Combine(installDir, "wsl", "install-state.ini");
            Dictionary<string, string> st = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            if (File.Exists(stateFile))
            {
                try { st = ParseKeyValues(File.ReadAllText(stateFile, Encoding.UTF8)); } catch { }
            }
            if (!installDirSet && st.ContainsKey("install_dir")) installDir = Path.GetFullPath(st["install_dir"]);
            string distro = distroSet ? distroArg : StateGet(st, "distro", DEFAULT_DISTRO);
            string appDir = Path.Combine(installDir, "app");
            string appExe = StateGet(st, "app_exe", Path.Combine(appDir, APP_NAME));
            string uninstallerExe = StateGet(st, "uninstaller_exe", Path.Combine(appDir, "eNSP-Clone-Uninstall.exe"));
            string ps1Path = StateGet(st, "uninstaller_ps1", Path.Combine(appDir, "eNSP-Clone-Uninstall.ps1"));
            string userDataDir = userDataDirSet ? userDataDirArg : StateGet(st, "user_data_dir", DefaultRootDir());
            string wslconfigPath = wslconfigSet ? wslconfigArg : StateGet(st, "wslconfig_path", Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".wslconfig"));
            string wslBackup = StateGet(st, "wslconfig_backup", "");
            string wslSnap = StateGet(st, "wslconfig_snapshot_sha256", "");
            string kernelFile = StateGet(st, "kernel_file", Path.Combine(installDir, "wsl", KERNEL_NAME));
            string stateFileToDelete = stateFile;
            string logDir = Path.Combine(userDataDir, "logs");
            try { Directory.CreateDirectory(logDir); } catch { }
            LogPath = Path.Combine(logDir, "uninstall-" + DateTime.Now.ToString("yyyyMMdd-HHmmss") + ".log");
            Log("eNSP-Clone 安全卸载开始");
            Log("安装目录: " + installDir + "；发行版: " + distro + "；状态文件: " + (File.Exists(stateFile) ? stateFile : "(无，按默认/参数处理)"));
            Log("默认保留: " + Path.Combine(userDataDir, "labs") + "、" + Path.Combine(userDataDir, "captures") + "、" + Path.Combine(userDataDir, "export") + "、" + Path.Combine(userDataDir, "settings.json") + "、logs");
            if (String.Equals(distro, "Ubuntu-26.04", StringComparison.OrdinalIgnoreCase) || String.Equals(distro, "docker-desktop", StringComparison.OrdinalIgnoreCase))
            {
                LogDiag("错误", "E-UNINSTALL-UNSAFE-DISTRO", "拒绝操作非专用发行版", "安全卸载只允许清理 eNSP Clone 专用发行版，绝不触碰 " + distro + "。", "请检查 --distro / 状态文件。", "distro=" + distro);
                return 1;
            }
            if (String.Equals(distro, "ensp-clone", StringComparison.OrdinalIgnoreCase) && !distroSet)
            {
                // normal product path; allow custom distro name recorded by installer (e.g. test instance)
                if (!st.ContainsKey("distro") && distro != DEFAULT_DISTRO) { Log("使用默认发行版名称 " + distro); }
            }
            bool ok = true;
            // 1) backup user data before anything destructive
            if (!String.IsNullOrEmpty(backupDir))
            {
                try
                {
                    string summary = BackupUserData(userDataDir, backupDir);
                    Log("用户数据备份完成: " + backupDir + "（" + summary + "）");
                }
                catch (Exception ex)
                {
                    LogDiag("错误", "E-UNINSTALL-BACKUP-FAILED", "备份用户数据失败", "为避免删除不可恢复数据，卸载已中止，未删除发行版或应用文件。", "请检查备份目录权限和磁盘空间后重试。", ex.Message);
                    return 1;
                }
            }
            else Log("未指定用户数据备份目录；默认保留用户拓扑/抓包/导出/设置/日志。");

            // 2) stop devices / backend
            int curlCode; string curlOut, curlErr;
            RunRaw("curl.exe", "-s -m 20 -X POST http://127.0.0.1:8010/api/stop-all", 25000, out curlCode, out curlOut, out curlErr);
            Log("已请求后端停止全部设备（无后端时忽略）: curl rc=" + curlCode);

            // 3) dedicated distro terminate + unregister
            if (DistroExists(distro))
            {
                ProcResult tr = RunWsl("--terminate " + QuoteArg(distro), 30000, true);
                Log("终止发行版 " + distro + " rc=" + tr.Code);
                ProcResult ur = RunWsl("--unregister " + QuoteArg(distro), 120000, true);
                if (ur.Code != 0)
                {
                    LogDiag("错误", "E-UNINSTALL-DISTRO-FAILED", "注销专用发行版失败", "wsl --unregister " + distro + " 失败。", "请先关闭占用该发行版的应用后重试；应用文件暂保留以便重试。", (ur.Err ?? "").Trim());
                    ok = false;
                }
                else Log("已注销专用发行版: " + distro + "（其中的后端/Docker 镜像/容器数据已删除）");
            }
            else Log("专用发行版 " + distro + " 不存在，跳过注销（幂等）");
            if (!ok)
            {
                Log("卸载中止：发行版仍在，保留应用与配置；请处理错误后重新运行卸载器。");
                return 1;
            }

            // 4) .wslconfig conditional restore
            string wslCreated = StateGet(st, "wslconfig_created", "");
            if (restoreWslConfig && wslCreated == "1")
            {
                // 安装前不存在 .wslconfig，由安装器新建：未被用户修改时删除，恢复原始“无配置”状态。
                if (File.Exists(wslconfigPath))
                {
                    string curSha = GetFileSha256(wslconfigPath);
                    if (!String.IsNullOrEmpty(wslSnap) && String.Equals(curSha, wslSnap, StringComparison.OrdinalIgnoreCase))
                    {
                        if (TryDeleteFile(wslconfigPath)) Log("已移除安装时新建的 .wslconfig（安装前不存在）: " + wslconfigPath);
                        else ok = false;
                    }
                    else Log("当前 .wslconfig 与安装写入状态不一致（用户已修改），保留当前配置。");
                }
                else Log(".wslconfig 当前不存在，无需移除（安装前也不存在）");
                if (!String.IsNullOrEmpty(wslBackup)) TryDeleteFile(wslBackup, false);
            }
            else if (restoreWslConfig)
            {
                if (!String.IsNullOrEmpty(wslSnap) && !String.IsNullOrEmpty(wslBackup) && File.Exists(wslBackup))
                {
                    if (File.Exists(wslconfigPath))
                    {
                        string curSha = GetFileSha256(wslconfigPath);
                        if (String.Equals(curSha, wslSnap, StringComparison.OrdinalIgnoreCase))
                        {
                            try
                            {
                                File.Copy(wslBackup, wslconfigPath, true);
                                Log("已恢复安装前 .wslconfig: " + wslconfigPath + "（备份 " + wslBackup + "）");
                                TryDeleteFile(wslBackup, false);
                            }
                            catch (Exception ex) { Log("恢复 .wslconfig 失败: " + ex.Message + "；备份保留: " + wslBackup); ok = false; }
                        }
                        else Log("当前 .wslconfig 与安装写入状态不一致（用户已修改），保留当前配置；备份保留: " + wslBackup);
                    }
                    else Log(".wslconfig 当前不存在，保持现状（不恢复备份）: " + wslconfigPath);
                }
                else Log("没有可用的安装前 .wslconfig 备份/快照，保留当前配置不变。");
            }
            else Log("按参数跳过 .wslconfig 恢复，保留当前配置。");

            // 5) user data delete only if explicitly requested
            if (deleteUserData)
            {
                foreach (string name in new string[] { "labs", "captures" })
                {
                    string p = Path.Combine(userDataDir, name);
                    if (TryDeleteDir(p)) Log("已按用户选择删除用户目录: " + p);
                    else ok = false;
                }
                string sp = Path.Combine(userDataDir, "settings.json");
                if (TryDeleteFile(sp)) Log("已按用户选择删除: " + sp);
                else ok = false;
                Log("export 目录按产品约定始终保留: " + Path.Combine(userDataDir, "export"));
            }
            else Log("保留用户数据（labs / captures / settings.json / export / logs）。");

            // 6) shortcuts / registry / app files
            string selfPath = Assembly.GetExecutingAssembly().Location;
            string sd = StateGet(st, "shortcut_desktop", "");
            string ss = StateGet(st, "shortcut_startmenu", "");
            if (!File.Exists(stateFile))
            {
                // legacy install without state: only standard named shortcuts
                try { sd = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "eNSP 克隆.lnk"); } catch { }
                try { ss = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "eNSP 克隆.lnk"); } catch { }
            }
            if (!String.IsNullOrEmpty(sd)) { if (TryDeleteFile(sd)) Log("已移除快捷方式/或不存在: " + sd); }
            if (!String.IsNullOrEmpty(ss)) { if (TryDeleteFile(ss)) Log("已移除开始菜单快捷方式/或不存在: " + ss); }
            try
            {
                // WSL 可能为发行版在开始菜单 Programs 下创建同名空目录，注销发行版后清理它（仅当为空）。
                string wslMenuDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), distro);
                if (Directory.Exists(wslMenuDir) && Directory.GetFileSystemEntries(wslMenuDir).Length == 0)
                {
                    Directory.Delete(wslMenuDir, false);
                    Log("已清理 WSL 创建的空开始菜单目录: " + wslMenuDir);
                }
            }
            catch (Exception ex) { Log("清理 WSL 开始菜单空目录失败（不影响卸载）: " + ex.Message); }
            UnregisterUninstallEntry();
            // stop any residual dockerd/uvicorn in WSL is handled by terminate/unregister
            if (!String.Equals(Path.GetFullPath(selfPath), Path.GetFullPath(appExe), StringComparison.OrdinalIgnoreCase))
                TryDeleteFile(appExe, true);
            TryDeleteFile(ps1Path, true);
            TryDeleteFile(kernelFile, true);
            TryDeleteFile(Path.Combine(installDir, "wsl", "ensp_install_inside.sh"), true);
            TryDeleteFile(Path.Combine(installDir, "wsl", "backend.tar"), true);
            TryDeleteFile(Path.Combine(installDir, "wsl", "eNSP-Clone-Setup-Resume.exe"), true);
            string stateCacheDir = StateGet(st, "download_cache_dir", Path.Combine(installDir, "wsl", "download-cache"));
            if (!String.IsNullOrEmpty(stateCacheDir)) TryDeleteDir(stateCacheDir, true);
            TryDeleteFile(Path.Combine(installDir, "install.log"), true);
            TryDeleteFile(Path.Combine(installDir, "logs", "wsl-msi-install.log"), true);
            // remove self (uninstaller copy) before empty-directory cleanup
            if (File.Exists(uninstallerExe))
            {
                if (String.Equals(Path.GetFullPath(selfPath), Path.GetFullPath(uninstallerExe), StringComparison.OrdinalIgnoreCase))
                    ScheduleSelfDelete(uninstallerExe);
                else TryDeleteFile(uninstallerExe, true);
            }
            else if (File.Exists(selfPath) && String.Equals(Path.GetFullPath(selfPath), Path.GetFullPath(uninstallerExe), StringComparison.OrdinalIgnoreCase))
                ScheduleSelfDelete(uninstallerExe);
            // remove upgrade backups under installDir/wsl/backups
            TryDeleteDir(Path.Combine(installDir, "wsl", "backups"), true);
            // state file and empty dirs
            TryDeleteFile(stateFileToDelete, true);
            try
            {
                if (Directory.Exists(appDir) && Directory.GetFileSystemEntries(appDir).Length == 0) Directory.Delete(appDir, false);
                string wslDir = Path.Combine(installDir, "wsl");
                if (Directory.Exists(wslDir) && Directory.GetFileSystemEntries(wslDir).Length == 0) Directory.Delete(wslDir, false);
                string bkDir = Path.Combine(installDir, "backups");
                if (Directory.Exists(bkDir) && Directory.GetFileSystemEntries(bkDir).Length == 0) Directory.Delete(bkDir, false);
                string tmpDir = Path.Combine(installDir, "temp");
                if (Directory.Exists(tmpDir) && Directory.GetFileSystemEntries(tmpDir).Length == 0) Directory.Delete(tmpDir, false);
                if (Directory.Exists(installDir) && Directory.GetFileSystemEntries(installDir).Length == 0) Directory.Delete(installDir, false);
            }
            catch { }
            Log("卸载结果: " + (ok ? "完成" : "部分完成（请查看上方警告）"));
            Log("诊断日志: " + LogPath);
            return ok ? 0 : 1;
        }

        static int DoRollback(string distro, string installDir, string backupFile)
        {
            if (String.IsNullOrEmpty(backupFile) || !File.Exists(backupFile))
            {
                LogDiag("错误", "E-ROLLBACK-FILE-MISSING", "找不到回滚备份", "指定的发行版备份 tar 不存在: " + (backupFile ?? "(空)"), "请确认 --rollback-from 路径。", "");
                return 1;
            }
            if (String.Equals(distro, "Ubuntu-26.04", StringComparison.OrdinalIgnoreCase) || String.Equals(distro, "docker-desktop", StringComparison.OrdinalIgnoreCase))
            {
                LogDiag("错误", "E-ROLLBACK-UNSAFE-DISTRO", "拒绝操作非专用发行版", "回滚只允许替换 eNSP Clone 专用发行版。", "请检查 --distro。", "distro=" + distro);
                return 1;
            }
            string distroDir = Path.Combine(installDir, "wsl", distro);
            Log("开始回滚发行版 " + distro + "：backup=" + backupFile);
            if (DistroExists(distro))
            {
                RunWsl("--terminate " + QuoteArg(distro), 30000, true);
                ProcResult ur = RunWsl("--unregister " + QuoteArg(distro), 120000, true);
                if (ur.Code != 0) { Log("回滚失败：无法注销当前发行版: " + (ur.Err ?? "").Trim()); return 1; }
            }
            Directory.CreateDirectory(distroDir);
            ProcResult imp = RunWsl("--import " + QuoteArg(distro) + " " + QuoteArg(distroDir) + " " + QuoteArg(backupFile) + " --version 2", 0, true);
            if (imp.Code != 0) { Log("回滚失败：wsl --import 返回 " + imp.Code + ": " + (imp.Err ?? "").Trim()); return 1; }
            Log("回滚完成：已从备份恢复专用发行版 " + distro);
            return 0;
        }

        [STAThread]
        static int Main(string[] args)
        {
            Console.OutputEncoding = Encoding.UTF8;
            try
            {
                ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12;
                int rc = RunMain(args);
                // 顶层归一化：40/41 等非约定内部退出码绝不原样透传给用户。
                if (rc != 0 && rc != 1 && rc != 3010)
                {
                    string title = (rc == 40 || rc == 41) ? "子进程/安装器返回非受控错误码 " + rc : "安装器返回非约定错误码 " + rc;
                    LogDiag("错误", "E-CHILD-EXIT-" + rc, title,
                        "安装流程捕获到未归一化的返回码 " + rc + "，已停止后续操作。",
                        "请查看上方错误代码、日志和处理建议；重新运行安装器可继续/回滚。",
                        "raw_exit_code=" + rc);
                    return 1;
                }
                return rc;
            }
            catch (InstallerException iex)
            {
                LogDiag("错误", iex.Code, iex.Title, iex.Message, iex.ActionText, iex.Details);
                Log("安装失败 [" + iex.Code + "]；日志: " + (String.IsNullOrEmpty(LogPath) ? "(控制台输出)" : LogPath));
                return iex.ExitCode == 3010 ? 3010 : 1;
            }
            catch (Exception ex)
            {
                LogDiag("错误", "E-UNHANDLED-EXCEPTION", "安装器发生未处理异常，已安全中止",
                    ex.Message, "安装流程已停止并记录诊断，不会无提示闪退；请保留日志并重新运行或反馈。",
                    FlattenException(ex));
                return 1;
            }
        }

        static int RunMain(string[] args)
        {
            string installDir = DefaultRootDir();
            string distro = DEFAULT_DISTRO;
            string imagesDir = "";
            bool dryRun = false, noImages = false, uninstall = false, yes = false, noShortcut = false, preflightOnly = false, resumeMode = false;
            bool upgradeMode = false, deleteUserData = false, restoreWslConfig = true;
            bool downloadOnly = false, offlineOnly = false, onlineOnly = false, releaseInfoOnly = false;
            string selfTestConfig = "";
            string rollbackFrom = "", wslconfigArg = "", stateFileArg = "", backupDir = "", userDataDirArg = "";
            string downloadBase = "", cacheDirOverride = "";
            int retryCount = 5, retryDelayMs = 2000;
            bool installDirSet = false, distroSet = false, wslconfigSet = false, userDataDirSet = false;
            foreach (string a in args)
            {
                if (a == "--dry-run") dryRun = true;
                else if (a == "--no-images") noImages = true;
                else if (a == "--uninstall") uninstall = true;
                else if (a == "--yes") yes = true;
                else if (a == "--no-shortcut") noShortcut = true;
                else if (a == "--preflight") preflightOnly = true;
                else if (a == "--resume") resumeMode = true;
                else if (a == "--elevated") { }
                else if (a == "--upgrade") upgradeMode = true;
                else if (a == "--delete-user-data") deleteUserData = true;
                else if (a == "--restore-wslconfig") restoreWslConfig = true;
                else if (a == "--no-restore-wslconfig") restoreWslConfig = false;
                else if (a == "--download-only") downloadOnly = true;
                else if (a == "--offline") offlineOnly = true;
                else if (a == "--online") onlineOnly = true;
                else if (a == "--release-info") releaseInfoOnly = true;
                else if (a.StartsWith("--download-base=")) downloadBase = a.Substring("--download-base=".Length);
                else if (a.StartsWith("--cache-dir=")) cacheDirOverride = a.Substring("--cache-dir=".Length);
                else if (a.StartsWith("--retry-count=")) { if (!Int32.TryParse(a.Substring("--retry-count=".Length), out retryCount) || retryCount < 1 || retryCount > 20) throw new InstallerException("E-ARGUMENT", "参数无效", "--retry-count 需要 1 到 20 的整数。", "请检查命令行参数。", a); }
                else if (a.StartsWith("--retry-delay-ms=")) { if (!Int32.TryParse(a.Substring("--retry-delay-ms=".Length), out retryDelayMs) || retryDelayMs < 0 || retryDelayMs > 60000) throw new InstallerException("E-ARGUMENT", "参数无效", "--retry-delay-ms 需要 0 到 60000 的整数。", "请检查命令行参数。", a); }
                else if (a.StartsWith("--rollback-from=")) rollbackFrom = a.Substring("--rollback-from=".Length);
                else if (a.StartsWith("--wslconfig-path=")) { wslconfigArg = a.Substring("--wslconfig-path=".Length); wslconfigSet = true; }
                else if (a.StartsWith("--state-file=")) stateFileArg = a.Substring("--state-file=".Length);
                else if (a.StartsWith("--backup-dir=")) backupDir = a.Substring("--backup-dir=".Length);
                else if (a.StartsWith("--user-data-dir=")) { userDataDirArg = a.Substring("--user-data-dir=".Length); userDataDirSet = true; }
                else if (a.StartsWith("--selftest-config=")) selfTestConfig = a.Substring("--selftest-config=".Length);
                else if (a.StartsWith("--install-dir=")) { installDir = a.Substring("--install-dir=".Length); installDirSet = true; }
                else if (a.StartsWith("--distro=")) { distro = a.Substring("--distro=".Length); distroSet = true; }
                else if (a.StartsWith("--images-dir=")) imagesDir = a.Substring("--images-dir=".Length);
                else if (a == "--help" || a == "-h")
                {
                    Console.WriteLine("eNSP-Clone 安装器 " + VERSION);
                    Console.WriteLine("用法: eNSP-Clone-Setup.exe [--dry-run] [--preflight] [--download-only] [--offline|--online] [--download-base=URL] [--cache-dir=DIR] [--retry-count=N] [--retry-delay-ms=MS] [--upgrade] [--no-images] [--no-shortcut] [--install-dir=DIR] [--wslconfig-path=FILE]");
                    Console.WriteLine("      eNSP-Clone-Setup.exe --release-info");
                    Console.WriteLine("      eNSP-Clone-Setup.exe --uninstall --yes [--backup-dir=DIR] [--delete-user-data] [--no-restore-wslconfig] [--state-file=FILE]");
                    Console.WriteLine("      eNSP-Clone-Setup.exe --rollback-from=BACKUP.tar --yes --install-dir=DIR");
                    return 0;
                }
                else throw new InstallerException("E-ARGUMENT", "未知安装参数", "不支持的参数: " + a, "运行 --help 查看支持的参数。", "");
            }
            if (releaseInfoOnly)
            {
                string info = GetOnlineReleaseInfo();
                if (String.IsNullOrEmpty(info))
                {
                    Console.WriteLine("NO_EMBEDDED_ONLINE_MANIFEST");
                    return 1;
                }
                Console.Write(info);
                return 0;
            }
            installDir = Path.GetFullPath(installDir);
            try { Directory.CreateDirectory(installDir); }
            catch (Exception ex)
            {
                throw new InstallerException("E-PERMISSIONS", "无法创建安装目录",
                    "安装目录不可写: " + installDir + " (" + ex.Message + ")",
                    "请以管理员身份运行安装器，或用 --install-dir 指定有写权限的目录。", FlattenException(ex));
            }
            LogPath = Path.Combine(installDir, "install.log");

            Log("eNSP-Clone 安装器 " + VERSION + (resumeMode ? "（重启后续跑）" : ""));
            Log("安装目录: " + installDir + "，发行版: " + distro + "，镜像来源: " + (noImages ? "--no-images" : (String.IsNullOrEmpty(imagesDir) ? "安装包内嵌" : imagesDir)));

            if (selfTestConfig.Length > 0)
            {
                string bk;
                bool ch = MergeWslConfig(selfTestConfig, @"D:\test\wsl\bzImage-wsl-tipc-kvm", installDir, out bk);
                Log("SELFTEST_CONFIG changed=" + ch + " backup=" + bk);
                return 0;
            }

            if (uninstall)
            {
                if (!yes)
                {
                    Log("卸载会终止并注销专用 WSL 发行版及安装文件。请从 Windows 设置 → 应用运行卸载界面，或加 --yes 执行命令行卸载。");
                    return 2;
                }
                return DoUninstall(installDir, installDirSet, distro, distroSet, stateFileArg, backupDir, deleteUserData, restoreWslConfig, userDataDirArg, userDataDirSet, wslconfigArg, wslconfigSet);
            }

            if (!String.IsNullOrEmpty(rollbackFrom))
            {
                if (!yes)
                {
                    Log("回滚会终止并注销当前专用发行版后导入备份。确认执行请加 --yes。");
                    return 2;
                }
                return DoRollback(distro, installDir, rollbackFrom);
            }

            string exePath = Assembly.GetExecutingAssembly().Location;
            string payloadPath = "";
            long payloadStart = 0, exeSize = 0;
            Dictionary<string, PayloadEntry> entries = null;
            bool usingOnline = false;
            // 优先复用内嵌/同目录离线 payload，确保既有离线包和离线验收模式不被破坏。
            if (!onlineOnly)
            {
                try
                {
                    entries = ReadManifestFromFile(exePath, out payloadStart, out exeSize);
                    payloadPath = exePath;
                }
                catch (InvalidDataException) { entries = null; }
                if (entries == null)
                {
                    string sibling = Path.Combine(Path.GetDirectoryName(exePath), "eNSP-Clone-Payload.dat");
                    if (File.Exists(sibling))
                    {
                        try
                        {
                            entries = ReadManifestFromFile(sibling, out payloadStart, out exeSize);
                            payloadPath = sibling;
                        }
                        catch (Exception ex)
                        {
                            throw new InstallerException("E-PAYLOAD-BAD", "离线 Payload 无效",
                                "同目录 eNSP-Clone-Payload.dat 无法解析: " + ex.Message,
                                "请删除损坏的同目录 payload，或下载官方在线版 Setup.exe 让其自动下载校验。", FlattenException(ex));
                        }
                    }
                }
            }
            if (entries == null)
            {
                OnlineRelease probe = null;
                bool hasOnline = false;
                if (!offlineOnly) hasOnline = TryLoadOnlineRelease(out probe);
                if (hasOnline && preflightOnly)
                {
                    int preExit2 = 0;
                    bool pOK2 = PreflightEnvironment(installDir, imagesDir, noImages, true, true, false, "", args, out preExit2);
                    Log(pOK2 ? "PREFLIGHT_OK" : "PREFLIGHT_FAILED");
                    return pOK2 ? 0 : 1;
                }
                if (hasOnline)
                {
                    payloadPath = PrepareOnlinePayload(installDir, downloadBase, retryCount, retryDelayMs, cacheDirOverride);
                    entries = ReadManifestFromFile(payloadPath, out payloadStart, out exeSize);
                    usingOnline = true;
                }
                else
                {
                    try { entries = ReadManifest(exePath, out payloadPath, out payloadStart, out exeSize); }
                    catch (Exception ex)
                    {
                        throw new InstallerException("E-PAYLOAD-MISSING", "找不到安装 Payload",
                            ex.Message, "请使用官方在线版 Setup.exe 并保持网络畅通，或使用包含本地 Payload 的离线包。", FlattenException(ex));
                    }
                }
            }
            try
            {
                List<string> must = new List<string> { ROOTFS_NAME, BACKEND_NAME, KERNEL_NAME, APP_NAME, WSL_MSI_NAME };
                if (!noImages && String.IsNullOrEmpty(imagesDir))
                {
                    foreach (string imageName in IMAGE_PAYLOAD_NAMES) must.Add(imageName);
                }
                foreach (string name in must) GetRequired(entries, name);
            }
            catch (Exception ex)
            {
                throw new InstallerException("E-PAYLOAD-BAD", "安装包校验失败", ex.Message,
                    "请重新下载官方 Setup.exe 及其 Release 分卷。", FlattenException(ex));
            }
            string sourceKind = payloadPath == exePath ? "（内嵌）" : (usingOnline ? "（在线分卷合并缓存）" : "（同目录离线 payload）");
            Log("安装数据源: " + payloadPath + "，大小 " + (exeSize / 1048576) + " MiB，payload 条目 " + entries.Count + " 个，起点 " + payloadStart + sourceKind);
            FileStream exeFs = File.OpenRead(payloadPath);
            try
            {
                if (!preflightOnly)
                {
                    foreach (PayloadEntry e in entries.Values)
                    {
                        Log("校验 payload: " + e.Name + " (" + (e.Size / 1048576) + " MiB) ...");
                        CheckEntryHash(exeFs, e, payloadStart);
                    }
                    Log("全部 payload 完整性校验通过（含 WSL MSI 与设备镜像）");
                }
            }
            catch (Exception ex)
            {
                exeFs.Close();
                throw new InstallerException("E-PAYLOAD-HASH", "payload 完整性校验失败", ex.Message,
                    "请删除缓存后重新下载（默认缓存目录: " + (String.IsNullOrEmpty(CachedDownloadDir) ? Path.Combine(installDir, "wsl", "download-cache") : CachedDownloadDir) + "）。", FlattenException(ex));
            }
            if (downloadOnly)
            {
                exeFs.Close();
                Log("DOWNLOAD_ONLY_OK：安装数据源完整，校验通过；" + (usingOnline ? "缓存保留在 " + CachedDownloadDir : "使用本地 payload"));
                return 0;
            }
            if (dryRun)
            {
                exeFs.Close();
                Log("DRY-RUN OK：安装包完整，校验通过；未写入任何文件或 WSL 配置。");
                return 0;
            }
            if (preflightOnly)
            {
                int preExit = 0;
                bool pOK = PreflightEnvironment(installDir, imagesDir, noImages, true,
                    String.IsNullOrEmpty(imagesDir) && !noImages, false, "", args, out preExit);
                exeFs.Close();
                Log(pOK ? "PREFLIGHT_OK" : "PREFLIGHT_FAILED");
                return pOK ? 0 : 1;
            }

            string wslDir = Path.Combine(installDir, "wsl");
            Directory.CreateDirectory(wslDir);
            string tempDir = Path.Combine(installDir, "temp");
            try { Directory.CreateDirectory(tempDir); } catch { tempDir = Path.GetTempPath(); }
            string kernelPath = Path.Combine(wslDir, KERNEL_NAME);
            string backendTar = Path.Combine(wslDir, BACKEND_NAME);
            string insideScript = Path.Combine(wslDir, "ensp_install_inside.sh");
            string appDir = Path.Combine(installDir, "app");
            Directory.CreateDirectory(appDir);
            string appExe = Path.Combine(appDir, APP_NAME);
            string distroDir = Path.Combine(wslDir, distro);
            string stamp = DateTime.Now.ToString("HHmmss") + "-" + System.Diagnostics.Process.GetCurrentProcess().Id;
            string rootfsGz = Path.Combine(tempDir, "ensp-setup-" + stamp + "-rootfs.tar.gz");
            string rootfsTar = Path.Combine(tempDir, "ensp-setup-" + stamp + "-rootfs.tar");
            string wslMsiTemp = Path.Combine(tempDir, "ensp-setup-" + stamp + "-wsl.msi");
            string configBackup = "";
            bool installed = false;
            string upgradeBackup = "";
            string wslconfigPath = wslconfigSet ? wslconfigArg : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".wslconfig");
            bool wslConfigExistedBefore = false;
            bool configChanged = false;
            string configShaAfterWrite = "";
            string stateFile = Path.Combine(wslDir, "install-state.ini");
            string uninstallerExe = Path.Combine(appDir, "eNSP-Clone-Uninstall.exe");
            string uninstallerPs1 = Path.Combine(appDir, "eNSP-Clone-Uninstall.ps1");
            string shortcutDesktop = "", shortcutStart = "";
            List<string> tempImageFiles = new List<string>();
            try
            {
                Log("[1/7] 提取内核、后端、桌面程序、WSL MSI");
                if (File.Exists(kernelPath) && String.Equals(GetFileSha256(kernelPath), entries[KERNEL_NAME].Sha256, StringComparison.OrdinalIgnoreCase))
                    Log("内核已存在且哈希一致，保留现有文件（WSL 运行时该文件被占用，不能覆盖）: " + kernelPath);
                else
                {
                    CopyRange(exeFs, payloadStart + entries[KERNEL_NAME].Offset, entries[KERNEL_NAME].Size, kernelPath);
                    Log("内核: " + kernelPath + " sha256=" + GetFileSha256(kernelPath));
                }
                CopyRange(exeFs, payloadStart + entries[BACKEND_NAME].Offset, entries[BACKEND_NAME].Size, backendTar);
                CopyRange(exeFs, payloadStart + entries[APP_NAME].Offset, entries[APP_NAME].Size, appExe);
                CopyRange(exeFs, payloadStart + entries[WSL_MSI_NAME].Offset, entries[WSL_MSI_NAME].Size, wslMsiTemp);
                Log("WSL MSI 已提取并校验: " + wslMsiTemp);

                int repairExit = 0;
                bool embeddedImages = !noImages && String.IsNullOrEmpty(imagesDir);
                if (!PreflightEnvironment(installDir, imagesDir, noImages, true, embeddedImages, true, wslMsiTemp, args, out repairExit))
                {
                    exeFs.Close();
                    Log("安装预检未通过或已安排重启后续跑（退出码 " + repairExit + "），未修改已安装发行版。");
                    return repairExit != 0 ? repairExit : 1;
                }
                if (DistroExists(distro))
                {
                    if (!upgradeMode)
                    {
                        exeFs.Close();
                        LogDiag("错误", "E-DISTRO-EXISTS", "已存在 WSL 发行版 " + distro,
                            "为避免覆盖已有数据，安装器不自动重装。",
                            "如需升级请加 --upgrade（会先导出备份再替换，失败时尝试自动恢复）；或先安全卸载已有发行版。",
                            "distro=" + distro);
                        return 1;
                    }
                    Log("[升级] 检测到已有发行版，先导出备份并注销旧发行版...");
                    string backupDirU = Path.Combine(wslDir, "backups");
                    Directory.CreateDirectory(backupDirU);
                    upgradeBackup = Path.Combine(backupDirU, distro + "-" + DateTime.Now.ToString("yyyyMMdd-HHmmss") + ".tar");
                    RunWsl("--terminate " + QuoteArg(distro), 30000, false);
                    ProcResult exp = RunWsl("--export " + QuoteArg(distro) + " " + QuoteArg(upgradeBackup), 0, true);
                    if (exp.Code != 0)
                    {
                        Log("升级中止：导出旧发行版备份失败: " + (exp.Err ?? "").Trim());
                        exeFs.Close();
                        return 1;
                    }
                    Log("旧发行版备份完成: " + upgradeBackup);
                    ProcResult ur0 = RunWsl("--unregister " + QuoteArg(distro), 120000, true);
                    if (ur0.Code != 0)
                    {
                        Log("升级中止：注销旧发行版失败: " + (ur0.Err ?? "").Trim());
                        exeFs.Close();
                        return 1;
                    }
                    Log("旧发行版已注销，开始安装新版本");
                }

                Log("[2/7] 备份并合并 .wslconfig（全局设置，影响该用户所有 WSL2 发行版）");
                Log("WSL 内存上限: memory=" + RecommendedWslMemory() + "（16GB 及以上固定 8GB，低内存机器按物理内存自动减半）");
                wslConfigExistedBefore = File.Exists(wslconfigPath);
                configChanged = MergeWslConfig(wslconfigPath, kernelPath, installDir, out configBackup);
                if (configChanged)
                {
                    configShaAfterWrite = File.Exists(wslconfigPath) ? GetFileSha256(wslconfigPath) : "";
                    Log("已更新 " + wslconfigPath + (configBackup.Length > 0 ? "；备份: " + configBackup : "（新文件）"));
                    Log("提示: 若已有 WSL 发行版在运行，新的 kernel/nestedVirtualization 需要重启 WSL 后生效；安装器不会自动关闭其他发行版。");
                }
                else Log(".wslconfig 已符合当前内核设置，无需修改");

                Log("[3/7] 解压私有根文件系统并导入 WSL2 发行版 " + distro + "（约 1-2 分钟）");
                CopyRange(exeFs, payloadStart + entries[ROOTFS_NAME].Offset, entries[ROOTFS_NAME].Size, rootfsGz);
                Log("rootfs 压缩包 sha256=" + GetFileSha256(rootfsGz));
                using (FileStream gz = File.OpenRead(rootfsGz))
                using (GZipStream gs = new GZipStream(gz, CompressionMode.Decompress))
                using (FileStream tarOut = File.Create(rootfsTar))
                {
                    byte[] buf = new byte[1024 * 1024];
                    int n;
                    long total = 0;
                    while ((n = gs.Read(buf, 0, buf.Length)) > 0) { tarOut.Write(buf, 0, n); total += n; }
                    Log("rootfs.tar 解压完成: " + (total / 1048576) + " MiB");
                }
                File.Delete(rootfsGz);
                Directory.CreateDirectory(distroDir);
                ProcResult imp = RunWsl("--import " + QuoteArg(distro) + " " + QuoteArg(distroDir) + " " + QuoteArg(rootfsTar) + " --version 2", 0, true);
                if (imp.Code != 0) throw new Exception("wsl --import 失败 (rc=" + imp.Code + "): " + ((imp.Err ?? "").Trim() + " " + (imp.Out ?? "").Trim()).Trim());
                File.Delete(rootfsTar);
                installed = true;

                Log("[4/7] 部署后端与运行脚本到专用发行版");
                WriteInsideScript(insideScript);
                ProcResult ex = RunWsl("-d " + QuoteArg(distro) + " -u root -e bash " + QuoteArg(ToWslPath(insideScript)) + " extract-backend " + QuoteArg(ToWslPath(backendTar)), 120000, true);
                if (ex.Code != 0) throw new Exception("部署后端失败: " + ex.Err.Trim());
                ProcResult py = RunWsl("-d " + QuoteArg(distro) + " -u root -e /opt/ensp-clone/.venv/bin/python3 -c \"import fastapi, uvicorn; print('BACKEND_DEPS_OK')\"", 60000, false);
                if (py.Code != 0) throw new Exception("后端依赖自检失败: " + py.Err.Trim());
                Log("后端依赖自检通过");

                Log("[5/7] 预检专用发行版");
                ProcResult chk = RunWsl("-d " + QuoteArg(distro) + " -u root -e bash " + QuoteArg(ToWslPath(insideScript)) + " check", 30000, true);
                if (chk.Code != 0) throw new Exception("发行版自检失败: " + chk.Err.Trim());
                Dictionary<string, string> ck = ParseKeyValues(chk.Out);
                string tipcVal = Kv(ck, "TIPC");
                if (!String.Equals(tipcVal, "ok", StringComparison.OrdinalIgnoreCase))
                    throw new Exception("[E-TIPC-UNAVAILABLE] 发行版内 TIPC 不可用（KERNEL=" + Kv(ck, "KERNEL") + " TIPC_CONFIG=" + Kv(ck, "TIPC_CONFIG") + " TIPC=" + tipcVal + "）；请确认 .wslconfig 的 kernel 指向 bzImage-wsl-tipc-kvm 并在获准后重启 WSL，再检查 CONFIG_TIPC=y。");
                if (!String.Equals(Kv(ck, "KVM"), "yes", StringComparison.OrdinalIgnoreCase))
                    LogDiag("警告", "W-KVM-UNAVAILABLE", "专用发行版内未发现 /dev/kvm",
                        "Docker/TIPC 基础设备仍可运行，但 QEMU/KVM 设备功能不可用。",
                        "确认 .wslconfig 设置 nestedVirtualization=true、BIOS 虚拟化开启并重启 WSL；不会用 TCG 冒充 KVM。",
                        "KERNEL=" + Kv(ck, "KERNEL") + " CPU_VIRT=" + Kv(ck, "CPU_VIRT") + " KVM_CONFIG=" + Kv(ck, "KVM_CONFIG"));
                if (String.IsNullOrEmpty(Kv(ck, "DOCKERD")) || Kv(ck, "DOCKERD") == "no")
                    throw new Exception("[E-DOCKER-UNAVAILABLE] 发行版内未找到 dockerd，无法运行设备容器。");
                if (!String.Equals(Kv(ck, "BACKEND"), "yes", StringComparison.OrdinalIgnoreCase))
                    throw new Exception("[E-BACKEND-NOT-INSTALLED] 发行版内缺少 /opt/ensp-clone/app/main.py。");

                if (!noImages)
                {
                    Log("[6/7] 导入设备镜像");
                    ProcResult dk = RunWsl("-d " + QuoteArg(distro) + " -u root -e bash " + QuoteArg(ToWslPath(insideScript)) + " start-docker", 120000, true);
                    if (dk.Code != 0) throw new Exception("docker 启动失败: " + dk.Err.Trim());
                    if (!String.IsNullOrEmpty(imagesDir))
                    {
                        foreach (string name in REQUIRED_IMAGE_TARS)
                        {
                            string tar = Path.Combine(imagesDir, name);
                            Log("docker load: " + name);
                            ProcResult ld = RunWsl("-d " + QuoteArg(distro) + " -u root -e bash " + QuoteArg(ToWslPath(insideScript)) + " import-image " + QuoteArg(ToWslPath(tar)), 0, true);
                            if (ld.Code != 0) throw new Exception("[E-IMAGES-MISSING] docker load 失败 " + name + ": " + ld.Err.Trim());
                        }
                    }
                    else
                    {
                        int imgIdx = 0;
                        foreach (string imageName in IMAGE_PAYLOAD_NAMES)
                        {
                            imgIdx++;
                            PayloadEntry ie = entries[imageName];
                            string imgTemp = Path.Combine(tempDir, "ensp-setup-" + stamp + "-img-" + imgIdx + ".tar");
                            tempImageFiles.Add(imgTemp);
                            CopyRange(exeFs, payloadStart + ie.Offset, ie.Size, imgTemp);
                            Log("docker load(" + imgIdx + "/" + IMAGE_PAYLOAD_NAMES.Length + "): " + imageName + " (" + (ie.Size / 1048576) + " MiB)");
                            ProcResult ld = RunWsl("-d " + QuoteArg(distro) + " -u root -e bash " + QuoteArg(ToWslPath(insideScript)) + " import-image " + QuoteArg(ToWslPath(imgTemp)), 0, true);
                            try { if (File.Exists(imgTemp)) File.Delete(imgTemp); } catch { }
                            tempImageFiles.Remove(imgTemp);
                            if (ld.Code != 0) throw new Exception("[E-IMAGES-MISSING] 导入内嵌镜像失败 " + imageName + ": " + ld.Err.Trim());
                        }
                    }
                    ProcResult imgChk = RunWsl("-d " + QuoteArg(distro) + " -u root -e bash " + QuoteArg(ToWslPath(insideScript)) + " check-images", 60000, true);
                    if (imgChk.Code != 0)
                        throw new Exception("[E-IMAGES-MISSING] 导入后镜像标签校验失败（返回码 " + imgChk.Code + "）: " + (imgChk.Out ?? "").Trim() + " " + (imgChk.Err ?? "").Trim());
                    Log("镜像标签校验通过（6 个默认镜像，含 localhost/ensp-pc-sta:fixed）");
                    RunWsl("-d " + QuoteArg(distro) + " -u root -e bash " + QuoteArg(ToWslPath(insideScript)) + " stop-docker", 30000, false);
                }
                else
                {
                    Log("[6/7] 跳过镜像导入（指定了 --no-images，仅开发测试；产品交付前必须导入完整镜像）");
                }

                Log("[7/7] 完成安装收尾（快捷方式、卸载入口、安装状态）");
                if (!noShortcut)
                {
                    string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                    if (!String.IsNullOrEmpty(desktop) && Directory.Exists(desktop))
                    {
                        shortcutDesktop = Path.Combine(desktop, "eNSP 克隆.lnk");
                        CreateShortcut(shortcutDesktop, appExe, Path.GetDirectoryName(appExe));
                    }
                    try
                    {
                        string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
                        if (!String.IsNullOrEmpty(programs) && Directory.Exists(programs))
                        {
                            shortcutStart = Path.Combine(programs, "eNSP 克隆.lnk");
                            CreateShortcut(shortcutStart, appExe, Path.GetDirectoryName(appExe));
                        }
                    }
                    catch (Exception ex2) { Log("创建开始菜单快捷方式失败（不影响使用）: " + ex2.Message); }
                }
                try
                {
                    File.Copy(Assembly.GetExecutingAssembly().Location, uninstallerExe, true);
                    WriteUninstallGui(uninstallerPs1);
                    Log("已部署卸载器: " + uninstallerExe + " / " + uninstallerPs1);
                }
                catch (Exception ex2)
                {
                    throw new Exception("部署卸载器失败: " + ex2.Message);
                }
                string wslSha = File.Exists(wslconfigPath) ? GetFileSha256(wslconfigPath) : "";
                string prevBackup = "", prevRollback = "", prevWslCreated = "";
                if (File.Exists(stateFile))
                {
                    try
                    {
                        Dictionary<string, string> prev = ParseKeyValues(File.ReadAllText(stateFile, Encoding.UTF8));
                        prevBackup = StateGet(prev, "wslconfig_backup", "");
                        prevRollback = StateGet(prev, "rollback_backup", "");
                        prevWslCreated = StateGet(prev, "wslconfig_created", "");
                    }
                    catch { }
                }
                // 记录 .wslconfig 是否由本产品新建（安装前不存在）：卸载时仅在未被用户修改的情况下移除它。
                // 升级时继承旧状态的 created 标志，因为升级前文件已由旧版本创建。
                string wslConfigCreated = (!wslConfigExistedBefore || prevWslCreated == "1") ? "1" : "0";
                if (String.IsNullOrEmpty(configBackup) && !String.IsNullOrEmpty(prevBackup) && File.Exists(prevBackup))
                    configBackup = prevBackup;
                if (String.IsNullOrEmpty(upgradeBackup) && !String.IsNullOrEmpty(prevRollback))
                    upgradeBackup = prevRollback;
                Dictionary<string, string> stateKv = new Dictionary<string, string>();
                stateKv["version"] = "1";
                stateKv["distro"] = distro;
                stateKv["install_dir"] = installDir;
                stateKv["app_dir"] = appDir;
                stateKv["app_exe"] = appExe;
                stateKv["uninstaller_exe"] = uninstallerExe;
                stateKv["uninstaller_ps1"] = uninstallerPs1;
                stateKv["user_data_dir"] = userDataDirSet ? userDataDirArg : DefaultRootDir();
                stateKv["wslconfig_path"] = wslconfigPath;
                stateKv["wslconfig_backup"] = configBackup ?? "";
                stateKv["wslconfig_snapshot_sha256"] = wslSha;
                stateKv["wslconfig_created"] = wslConfigCreated;
                stateKv["kernel_file"] = kernelPath;
                stateKv["install_log"] = LogPath;
                stateKv["shortcut_desktop"] = shortcutDesktop;
                stateKv["shortcut_startmenu"] = shortcutStart;
                stateKv["rollback_backup"] = upgradeBackup;
                stateKv["download_cache_dir"] = CachedDownloadDir ?? "";
                stateKv["installed_at"] = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss");
                WriteInstallState(stateFile, stateKv);
                RegisterUninstallEntry(installDir, appExe, uninstallerExe, uninstallerPs1, stateFile);
                if (upgradeBackup.Length > 0) Log("升级回滚备份保留在: " + upgradeBackup + "（可用 --rollback-from= 恢复；卸载时会清理）");
                try { if (File.Exists(backendTar)) File.Delete(backendTar); } catch { }
                ClearResumeAfterReboot();
                try { exeFs.Close(); } catch { }
                TryDeleteFile(Path.Combine(wslDir, "eNSP-Clone-Setup-Resume.exe"), false);
                if (!String.IsNullOrEmpty(CachedDownloadDir)) CleanupDownloadCache(CachedDownloadDir, false);
                RunWsl("--terminate " + QuoteArg(distro), 30000, false);
                Log("安装完成。");
                Log("程序入口: " + appExe);
                Log("专用发行版: " + distro + "（目录 " + distroDir + "）");
                Log("卸载入口: Windows 设置 → 应用 → eNSP 克隆，或 " + uninstallerPs1);
                Log("日志: " + LogPath);
                return 0;
            }
            catch (ElevationExitException ee)
            {
                return ee.Code;
            }
            catch (Exception ex)
            {
                String code = ex is InstallerException ? ((InstallerException)ex).Code : "E-INSTALL-FAILED";
                String action = ex is InstallerException ? ((InstallerException)ex).ActionText : "已中止并回滚本次安装改动；请查看日志后重试。";
                LogDiag("错误", code, "安装失败，开始回滚", ex.Message, action, FlattenException(ex));
                if (installed)
                {
                    Log("尝试清理未完成安装的发行版 " + distro + " ...");
                    RunWsl("--terminate " + QuoteArg(distro), 20000, false);
                    ProcResult unreg = RunWsl("--unregister " + QuoteArg(distro), 120000, false);
                    if (unreg.Code != 0) Log("警告: 清理未完成发行版失败: " + (unreg.Err ?? "").Trim());
                }
                if (!String.IsNullOrEmpty(upgradeBackup) && File.Exists(upgradeBackup) && !DistroExists(distro))
                {
                    Log("升级失败，尝试从备份恢复旧发行版: " + upgradeBackup);
                    try { Directory.CreateDirectory(distroDir); } catch { }
                    ProcResult rr = RunWsl("--import " + QuoteArg(distro) + " " + QuoteArg(distroDir) + " " + QuoteArg(upgradeBackup) + " --version 2", 0, true);
                    if (rr.Code == 0) Log("旧发行版已从备份恢复成功");
                    else Log("警告：旧发行版自动恢复失败，备份仍保留在 " + upgradeBackup + "；可运行 --rollback-from=" + upgradeBackup + " 手动恢复");
                }
                if (configChanged)
                {
                    try
                    {
                        string curSha = File.Exists(wslconfigPath) ? GetFileSha256(wslconfigPath) : "";
                        if ((configShaAfterWrite.Length == 0 && !File.Exists(wslconfigPath)) || (configShaAfterWrite.Length > 0 && String.Equals(curSha, configShaAfterWrite, StringComparison.OrdinalIgnoreCase)))
                        {
                            if (wslConfigExistedBefore && !String.IsNullOrEmpty(configBackup) && File.Exists(configBackup))
                            {
                                File.Copy(configBackup, wslconfigPath, true);
                                Log("安装失败，已回滚 .wslconfig 到安装前内容（备份 " + configBackup + "）");
                            }
                            else if (!wslConfigExistedBefore)
                            {
                                if (File.Exists(wslconfigPath)) File.Delete(wslconfigPath);
                                Log("安装失败，已删除本次新建的 .wslconfig");
                            }
                        }
                        else Log("警告: .wslconfig 已被用户或其他程序修改，保留当前内容；安装前备份: " + configBackup);
                    }
                    catch (Exception rex) { Log("警告: 回滚 .wslconfig 失败: " + rex.Message + "；备份保留: " + configBackup); }
                }
                if (String.IsNullOrEmpty(upgradeBackup) && !upgradeMode)
                {
                    // 全新安装失败且未进入升级分支：清理本次可能已写入的壳文件/快捷方式/卸载入口，保留下载缓存以便重试。
                    TryDeleteFile(stateFile, false);
                    TryDeleteFile(uninstallerExe, false);
                    TryDeleteFile(uninstallerPs1, false);
                    if (!String.IsNullOrEmpty(shortcutDesktop)) TryDeleteFile(shortcutDesktop, false);
                    if (!String.IsNullOrEmpty(shortcutStart)) TryDeleteFile(shortcutStart, false);
                    TryDeleteFile(appExe, false);
                    TryDeleteFile(insideScript, false);
                    TryDeleteFile(backendTar, false);
                    UnregisterUninstallEntry();
                }
                Log("安装失败回滚完成；已完整校验的下载缓存保留用于重试" + (String.IsNullOrEmpty(CachedDownloadDir) ? "" : ": " + CachedDownloadDir));
                return 1;
            }
            finally
            {
                exeFs.Close();
                try { if (File.Exists(rootfsGz)) File.Delete(rootfsGz); } catch { }
                try { if (File.Exists(rootfsTar)) File.Delete(rootfsTar); } catch { }
                try { if (File.Exists(wslMsiTemp)) File.Delete(wslMsiTemp); } catch { }
                foreach (string tf in tempImageFiles) { try { if (File.Exists(tf)) File.Delete(tf); } catch { } }
                try
                {
                    if (!String.IsNullOrEmpty(tempDir) && Directory.Exists(tempDir) && Directory.GetFileSystemEntries(tempDir).Length == 0)
                        Directory.Delete(tempDir, false);
                }
                catch { }
            }
        }
    }
}
