using System.Reflection;
using System.Text.RegularExpressions;
using Envelope.Windows.Models;
using Envelope.Windows.Services;

namespace Envelope.Windows.ViewModels;

public sealed class AboutViewModel : PageViewModel
{
    private readonly IEnvelopeUiService _workspace;
    private string _signingFingerprint = string.Empty;

    public AboutViewModel(IEnvelopeUiService workspace) : base("About")
    {
        _workspace = workspace;
        var assembly = Assembly.GetExecutingAssembly();
        FullVersion = assembly
                    .GetCustomAttribute<AssemblyInformationalVersionAttribute>()?
                    .InformationalVersion
                    .Split('+')[0]
                ?? "0.0.000000.000000.000";
        Version = FullVersion;
        var buildTimestamp = Regex.Match(FullVersion, @"^0\.\d+\.(\d{6}\.\d{6}\.\d{3})$");
        Build = buildTimestamp.Success ? buildTimestamp.Groups[1].Value : "—";

        OpenManualCommand = new AsyncRelayCommand(_ => ExecuteAsync(UiAction.OpenUserManual));
        OpenSourceCommand = new AsyncRelayCommand(_ => ExecuteAsync(UiAction.OpenSourceRepository));
        OpenLicenseCommand = new AsyncRelayCommand(_ => ExecuteAsync(UiAction.OpenLicense));
    }

    public string Version { get; }

    public string FullVersion { get; }

    public string Build { get; }

    public string SigningFingerprint
    {
        get => _signingFingerprint;
        private set
        {
            if (SetProperty(ref _signingFingerprint, value))
            {
                OnPropertyChanged(nameof(HasSigningFingerprint));
            }
        }
    }

    public bool HasSigningFingerprint => !string.IsNullOrWhiteSpace(SigningFingerprint);

    public AsyncRelayCommand OpenManualCommand { get; }

    public AsyncRelayCommand OpenSourceCommand { get; }

    public AsyncRelayCommand OpenLicenseCommand { get; }

    public override void ApplySnapshot(UiWorkspaceSnapshot snapshot)
    {
        SigningFingerprint = snapshot.SigningFingerprint ?? string.Empty;
    }

    private async Task ExecuteAsync(UiAction action) =>
        await _workspace.ExecuteAsync(new UiOperationRequest(action));
}
