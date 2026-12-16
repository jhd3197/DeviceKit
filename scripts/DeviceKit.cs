// Double-click entry point for the self-contained Windows download.
// Keep the CLI and the GUI on the same install, first-run and open path.
using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal sealed class DeviceKit : Form
{
    protected override bool ShowWithoutActivation { get { return true; } }

    private DeviceKit()
    {
        Text = "Starting DeviceKit";
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        ControlBox = false;
        Width = 370;
        Height = 115;
        Controls.Add(new Label {
            Left = 16, Top = 12, AutoSize = true,
            Text = "Starting the dashboard. First setup can take a few minutes."
        });
        Controls.Add(new ProgressBar {
            Left = 16, Top = 39, Width = 320, Height = 12, Style = ProgressBarStyle.Marquee
        });
    }

    [STAThread]
    private static int Main(string[] args)
    {
        Application.EnableVisualStyles();
        var root = AppDomain.CurrentDomain.BaseDirectory;
        var options = "";
        ushort port;
        if (args.Length == 2 && args[0] == "--port" && ushort.TryParse(args[1], out port) && port > 0)
            options = " --port " + port;
        else if (args.Length != 0)
            return 2;
        try
        {
            var start = new ProcessStartInfo {
                WorkingDirectory = root,
                FileName = Path.Combine(root, @"runtime\python.exe"),
                Arguments = "-I -B -c \"import runpy,sys; sys.path.insert(0,'.'); " +
                    "runpy.run_path('devicekit_host.py',run_name='__main__')\" open" + options,
                UseShellExecute = false, CreateNoWindow = true, RedirectStandardError = true
            };
            using (var child = Process.Start(start))
            {
                var errors = child.StandardError.ReadToEndAsync();
                if (!child.WaitForExit(1200))
                {
                    using (var status = new DeviceKit())
                    using (var poll = new Timer { Interval = 200 })
                    {
                        poll.Tick += delegate { if (child.HasExited) status.Close(); };
                        poll.Start();
                        Application.Run(status);
                    }
                }
                if (child.ExitCode != 0)
                {
                    var detail = errors.Result.Trim();
                    throw new Exception(detail.Substring(Math.Max(0, detail.Length - 600)));
                }
            }
            return 0;
        }
        catch (Exception error)
        {
            // Scripted launches with a port must fail without waiting on a dialog.
            if (args.Length != 0)
            {
                Console.Error.WriteLine(error.Message);
                return 1;
            }
            MessageBox.Show("Could not open DeviceKit. Extract the entire ZIP and try again.\n\n" +
                error.Message, "DeviceKit", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
