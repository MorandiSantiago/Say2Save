// Compile with Installer.cs and Window.cs, using /main:PilotSmoke in an isolated test folder.
using System;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.WinForms;

class PilotSmoke {
    [STAThread]
    static int Main(string[] args) {
        Application.EnableVisualStyles();
        Environment.CurrentDirectory = AppDomain.CurrentDomain.BaseDirectory;
        if (args[0] == "installer") {
            if (File.Exists("install.ps1")) throw new Exception("Expected empty test folder");
            File.WriteAllText("install.ps1", "param([switch]$BundleOnly)\nWrite-Host 'M2N_STEP:8'\nStart-Sleep -Seconds 1\nexit 1");
            var form = new Installer();
            form.Shown += async (s,e) => {
                var action = form.Controls.OfType<Button>().Single();
                action.PerformClick();
                await Wait(() => form.Controls.OfType<ProgressBar>().Single().Value == 8);
                await Wait(() => action.Text == "Reintentar" && action.Enabled);
                File.WriteAllText("install.ps1", "param([switch]$BundleOnly)\nif (!$BundleOnly) { exit 1 }\nexit 0");
                action.PerformClick();
                await Wait(() => action.Text == "Abrir Say2Save");
                Console.WriteLine("PASS installation progress, error and retry");
                form.Close();
            };
            Application.Run(form);
            return 0;
        }
        if (Environment.GetEnvironmentVariable("M2N_PORT") != "18761" ||
            String.IsNullOrEmpty(Environment.GetEnvironmentVariable("M2N_DATA_DIR")))
            throw new Exception("Missing test library or port");
        var window = new MeetingWindow();
        bool clicked = false;
        window.Shown += async (s,e) => {
            var view = window.Controls.OfType<WebView2>().Single();
            await Wait(() => view.Source != null && view.Source.Port == 18761);
            bool voices = false;
            for (int i = 0; i < 200; ++i) {
                if (await view.ExecuteScriptAsync("document.readyState === 'complete' && !!document.querySelector('#application-shutdown')") == "true") {
                    await Task.Delay(1200);
                    if (!voices) {
                        await view.ExecuteScriptAsync("document.querySelector('a[href=\"/speakers\"]').click()");
                        voices = true;
                        await Task.Delay(500);
                        continue;
                    }
                    if (await view.ExecuteScriptAsync(
                        "location.pathname === '/speakers' && !!document.querySelector('#speaker-sample-file input[multiple]') " +
                        "&& !!document.querySelector('#speaker-file-selection') && !!document.querySelector('a[href=\"/meetings\"]')") != "true")
                        throw new Exception("Missing sample picker or library link");
                    Console.WriteLine("PASS library to speakers and two-take picker");
                    clicked = await view.ExecuteScriptAsync(
                        "document.getElementById('application-shutdown').click(); " +
                        "if(document.getElementById('shutdown-dialog').open) { " +
                        "setTimeout(()=>document.getElementById('confirm-application-shutdown').click(),100); true; }") == "true";
                    Console.WriteLine("Shutdown confirmed via UI: " + clicked);
                    return;
                }
                await Task.Delay(100);
            }
            throw new Exception("Missing shutdown control");
        };
        Application.Run(window);
        return clicked ? 0 : 1;
    }

    static async Task Wait(Func<bool> ready) {
        for (int i = 0; i < 300; ++i) {
            if (ready()) return;
            await Task.Delay(100);
        }
        throw new TimeoutException();
    }
}
