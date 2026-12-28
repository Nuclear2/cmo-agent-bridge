// CMO desktop dialogs. No mouse/keyboard input, activation, or focus calls.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Automation;
using Accessibility;

public sealed class CmoDialog
{
    public string id, type, title, text, allowed_action;
    public int message_count;
    public string[] messages;
    private IntPtr window;
    private string documentId;
    private bool previous, next;
    private IntPtr toolbar, okButton;

    [DllImport("oleacc.dll")]
    private static extern int AccessibleObjectFromWindow(IntPtr handle, uint objectId, ref Guid iid,
        [MarshalAs(UnmanagedType.Interface)] out IAccessible accessible);

    private static IAccessible Accessible(IntPtr handle, int pid)
    {
        var iid = typeof(IAccessible).GUID;
        IAccessible target;
        const uint OBJID_CLIENT = 0xfffffffc;
        if (!Owned(handle, pid) ||
            AccessibleObjectFromWindow(handle, OBJID_CLIENT, ref iid, out target) != 0)
            throw new InvalidOperationException("CMO control is unavailable.");
        return target;
    }

    // UIA Invoke on a WinForms ToolStrip can activate the owner. Ask the
    // verified toolbar's accessibility provider to perform its command directly.
    private void ToolbarButton(int pid, string name)
    {
        var bar = Accessible(toolbar, pid);
        for (int i = 1; i <= bar.accChildCount; i++) {
            var child = bar.get_accChild(i) as IAccessible;
            if (child != null && child.get_accName(0) == name &&
                (Convert.ToInt32(child.get_accState(0)) & 1) == 0) {
                child.accDoDefaultAction(0);
                return;
            }
        }
        throw new InvalidOperationException("Could not verify CMO message toolbar button.");
    }

    private delegate bool EnumProc(IntPtr hwnd, IntPtr param);
    [DllImport("user32.dll")] private static extern bool EnumWindows(EnumProc callback, IntPtr arg);
    [DllImport("user32.dll")] private static extern bool EnumChildWindows(IntPtr parent, EnumProc callback, IntPtr arg);
    [DllImport("user32.dll")] private static extern bool IsWindowEnabled(IntPtr hwnd);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    private static extern int GetClassName(IntPtr hwnd, StringBuilder name, int size);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    private static extern int GetWindowText(IntPtr hwnd, StringBuilder text, int size);

    private static bool Owned(IntPtr hwnd, int pid)
    {
        uint owner;
        return IsWindowVisible(hwnd) && GetWindowThreadProcessId(hwnd, out owner) != 0 && owner == pid;
    }

    private static AutomationElement Unique(AutomationElement root, TreeScope scope,
        AutomationProperty key, object value)
    {
        var items = root.FindAll(scope, new PropertyCondition(key, value));
        return items.Count == 1 ? items[0] : null;
    }

    // A message uses a WebView child process. Only get the document under the
    // selected game's own WebBrowser1. Never search content for action buttons.
    private string MessageText(AutomationElement root, int pid)
    {
        var browser = Unique(root, TreeScope.Children, AutomationElement.ControlTypeProperty, ControlType.Pane);
        if (browser == null || browser.Current.ProcessId != pid) return null;
        var doc = Unique(browser, TreeScope.Descendants, AutomationElement.ControlTypeProperty, ControlType.Document);
        object pattern;
        if (doc == null || !doc.TryGetCurrentPattern(TextPattern.Pattern, out pattern)) return null;
        if (message_count > 1) {
            var runtimeId = doc.GetRuntimeId();
            if (runtimeId != null && runtimeId.Length > 0)
                documentId = String.Join(":", runtimeId);
        }
        string value = ((TextPattern)pattern).DocumentRange.GetText(16001);
        return String.IsNullOrWhiteSpace(value) || value.Length > 16000 ? null : value.Trim();
    }

    private static bool EnabledButton(AutomationElement bar, int pid, string name)
    {
        var control = Unique(bar, TreeScope.Children, AutomationElement.NameProperty, name);
        return control != null && control.Current.ProcessId == pid &&
            control.Current.ControlType == ControlType.Button && control.Current.IsEnabled;
    }

    private static readonly Regex MessageTitle = new Regex(
        @"^([1-9][0-9]{0,3}) new messages? of type: (.+)$", RegexOptions.IgnoreCase);

    private void ReadMessage(AutomationElement root, int pid, Match match)
    {
        if (root.Current.FrameworkId != "WinForm" ||
            (root.Current.AutomationId != "" && root.Current.AutomationId != "NewMessageForm")) return;
        type = "message";
        message_count = Int32.Parse(match.Groups[1].Value);
        text = MessageText(root, pid);
        var bar = Unique(root, TreeScope.Children, AutomationElement.NameProperty, "ToolStrip1");
        if (text == null || bar == null || bar.Current.ProcessId != pid ||
            bar.Current.ControlType != ControlType.ToolBar || message_count > 16 ||
            !EnabledButton(bar, pid, "Close + Resume") || !EnabledButton(bar, pid, "Close")) return;
        previous = EnabledButton(bar, pid, "Previous");
        next = EnabledButton(bar, pid, "Next");
        toolbar = new IntPtr(bar.Current.NativeWindowHandle);
        if ((message_count == 1) != (!previous && !next)) return;
        allowed_action = message_count == 1 ? "close" : "read_all_and_close";
    }

    private void ReadEnd(AutomationElement root, int pid)
    {
        var body = Unique(root, TreeScope.Children, AutomationElement.ControlTypeProperty, ControlType.Text);
        if (body == null || body.Current.ProcessId != pid) return;
        text = body.Current.Name.Trim();
        const string notice = "The scenario has concluded. You will now be presented with the evaluation of your performance.";
        if (root.Current.FrameworkId != "WinForm" || text != notice) return;
        // The WinForms dark message box can hide its footer from UIA while the
        // parent is disabled. Inspect only the native buttons in this dialog.
        var buttons = new List<IntPtr>();
        EnumChildWindows(window, delegate(IntPtr child, IntPtr arg) {
            if (!Owned(child, pid)) return true;
            var cls = new StringBuilder(256);
            GetClassName(child, cls, cls.Capacity);
            if (cls.ToString().StartsWith("WindowsForms10.BUTTON.")) buttons.Add(child);
            return true;
        }, IntPtr.Zero);
        if (buttons.Count != 1 || !IsWindowEnabled(buttons[0])) return;
        okButton = buttons[0];
        if (!String.Equals(Accessible(okButton, pid).get_accName(0), "OK",
            StringComparison.OrdinalIgnoreCase)) return;
        type = "scenario_end";
        allowed_action = "ok";
        message_count = 1;
    }

    public static CmoDialog Inspect(int pid, long startMs)
    {
        var candidates = new List<IntPtr>();
        EnumWindows(delegate(IntPtr hwnd, IntPtr arg) {
            if (Owned(hwnd, pid)) {
                var caption = new StringBuilder(512);
                GetWindowText(hwnd, caption, caption.Capacity);
                string name = caption.ToString();
                if (name == "Scenario End" || MessageTitle.IsMatch(name)) candidates.Add(hwnd);
            }
            return true;
        }, IntPtr.Zero);
        if (candidates.Count == 0) return null;
        if (candidates.Count > 1) return new CmoDialog { type="unknown", title="Multiple CMO dialogs" };
        var handle = candidates[0];
        var root = AutomationElement.FromHandle(handle);
        if (root == null || root.Current.ProcessId != pid || !Owned(handle, pid)) return null;
        var row = new CmoDialog { type="unknown", title=root.Current.Name, window=handle };
        if (!IsWindowEnabled(handle)) return row;
        var match = MessageTitle.Match(row.title);
        if (match.Success) row.ReadMessage(root, pid, match);
        else if (row.title == "Scenario End") row.ReadEnd(root, pid);
        using (var hash = SHA256.Create()) {
            string key = String.Join("\n", pid, startMs, handle, row.type, row.title, row.text,
                row.allowed_action, row.previous, row.next);
            if (row.documentId != null) key += "\n" + row.documentId;
            row.id = BitConverter.ToString(hash.ComputeHash(Encoding.UTF8.GetBytes(key))).Replace("-", "").ToLowerInvariant();
        }
        return row;
    }

    private bool DocumentChanged(CmoDialog page)
    {
        return documentId != null && page.documentId != null && documentId != page.documentId;
    }

    private bool PageAdvanced(CmoDialog page, bool forward)
    {
        // The WebView replaces its document even between identical middle pages.
        // A provider without runtime IDs can still show a text or endpoint change.
        return page.allowed_action == "read_all_and_close" &&
            (forward ? next && page.previous : previous && page.next) &&
            (page.text != text || DocumentChanged(page) || page.previous != previous || page.next != next);
    }

    private CmoDialog TurnPage(int pid, long startMs, string button)
    {
        ToolbarButton(pid, button);
        var timer = Stopwatch.StartNew();
        CmoDialog prior = null;
        do {
            Thread.Sleep(50);
            CmoDialog page;
            try { page = Inspect(pid, startMs); }
            catch (ElementNotAvailableException) {
                if (timer.ElapsedMilliseconds >= 900) break;
                prior = null;
                continue;
            }
            if (page == null || page.window != window || title != page.title) break;
            // The toolbar can move before the WebView updates. Require a stable
            // replacement document or wait out the full budget for a button-only change.
            bool expired = timer.ElapsedMilliseconds >= 900;
            if (PageAdvanced(page, button == "Next")) {
                if (page.text != text) return page;
                if ((DocumentChanged(page) || expired) && prior != null && prior.id == page.id)
                    return page;
            }
            if (expired) break;
            prior = page;
        } while (true);
        throw new InvalidOperationException("Could not verify a new CMO message page. Left open.");
    }

    public static CmoDialog Acknowledge(int pid, long startMs, string expectedId)
    {
        var current = Inspect(pid, startMs);
        if (current == null || current.allowed_action == null || current.id != expectedId ||
            !Owned(current.window, pid)) throw new InvalidOperationException("CMO dialog changed or is not actionable.");
        if (current.type == "message") {
            var page = current;
            for (int i = 1; i < current.message_count && page.previous; ++i)
                page = page.TurnPage(pid, startMs, "Previous");
            if (page.previous) throw new InvalidOperationException("First page not verified.");
            var pages = new List<string> { page.text };
            int total = page.text.Length;
            while (page.next && pages.Count < current.message_count) {
                page = page.TurnPage(pid, startMs, "Next");
                pages.Add(page.text);
                total += page.text.Length;
            }
            if (page.next || pages.Count != current.message_count || total > 32000)
                throw new InvalidOperationException("Incomplete or oversized CMO message set. Left open.");
            if (current.message_count > 1) {
                var last = Inspect(pid, startMs);
                if (last == null || last.id != page.id)
                    throw new InvalidOperationException("CMO messages changed while being read. Left open.");
            }
            current.messages = pages.ToArray();
            // A generic window close can be ignored after navigation. Use the
            // verified message toolbar's Close action, never Close + Resume.
            page.ToolbarButton(pid, "Close");
        } else {
            var ok = Accessible(current.okButton, pid);
            if (!String.Equals(ok.get_accName(0), "OK", StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("The Scenario End button changed.");
            ok.accDoDefaultAction(0);
            current.messages = new string[] { current.text };
        }
        var timer = Stopwatch.StartNew();
        while (Owned(current.window, pid)) {
            if (timer.ElapsedMilliseconds > 1600) throw new TimeoutException("CMO did not close the selected dialog.");
            Thread.Sleep(30);
        }
        return current;
    }
}
