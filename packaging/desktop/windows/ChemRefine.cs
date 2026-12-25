// Build twice, once as a windowed program and once as a console program.
// The generated directory component identifies this build's private runtime.
using System;
using System.Diagnostics;
using System.IO;
using System.Text;
#if !CLI
using System.Windows.Forms;
#endif

internal static class ChemRefine
{
    // Windows passes a single command line to CreateProcess. Quote every
    // argument literally for the CRT, including embedded quotes, empty strings
    // and a path ending in a slash. No shell or command interpreter is used.
    private static void AppendArgument(StringBuilder command, string value)
    {
        command.Append(" \"");
        int slashes = 0;
        foreach (char c in value)
        {
            if (c == '\\')
            {
                slashes++;
                continue;
            }
            command.Append('\\', c == '"' ? 2 * slashes + 1 : slashes).Append(c);
            slashes = 0;
        }
        command.Append('\\', 2 * slashes).Append('"');
    }

    [STAThread]
    private static int Main(string[] args)
    {
        string root = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, Bundle.Directory);
        var command = new StringBuilder("-I -B -X utf8");
        AppendArgument(command, Path.Combine(root, "launch.py"));
#if CLI
        bool windowed = false;
        command.Append(" --cli");
        foreach (string arg in args)
            AppendArgument(command, arg);
#else
        bool windowed = args.Length == 0;
        if (!windowed)
        {
            if (args.Length != 1 || args[0] != "--self-test")
                return 2;
            command.Append(" --self-test");
        }
#endif
        try
        {
            var start = new ProcessStartInfo
            {
                FileName = Path.Combine(root, "python", windowed ? "pythonw.exe" : "python.exe"),
                WorkingDirectory = windowed ? root : Environment.CurrentDirectory,
                Arguments = command.ToString(),
                UseShellExecute = false,
#if !CLI
                CreateNoWindow = true
#endif
            };
            using (var child = Process.Start(start))
            {
                child.WaitForExit();
                return child.ExitCode;
            }
        }
        catch (Exception e)
        {
#if !CLI
            if (windowed)
                MessageBox.Show("Cannot start the bundled runtime. Please reinstall ChemRefine.",
                                "ChemRefine", MessageBoxButtons.OK, MessageBoxIcon.Error);
            else
#endif
                Console.Error.WriteLine(e.Message);
            return 1;
        }
    }
}
