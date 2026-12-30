namespace Envelope.Windows.Tests;

internal static class Program
{
    public static async Task<int> Main(string[] args)
    {
        Core.Networking.EnvelopeP2pTransport.LoopbackOnlyForVerification = true;
        if (args is ["--verify-group-budget"])
        {
            await GroupBudgetVerification.RunAsync();
            return 0;
        }
        if (args is ["--verify-mailbox-capacity"])
        {
            await MailboxCapacityVerification.RunAsync();
            return 0;
        }
        if (args is ["--verify-portable"])
        {
            await PortableRecoveryVerification.RunAsync();
            return 0;
        }
        if (args is ["--verify-read-interop"])
        {
            await MultiDeviceAccountVerification.RunReadInteropAsync();
            return 0;
        }
        if (args is ["--verify-offline-size", var mib])
        {
            try
            {
                await OfflineSizeVerification.RunAsync(int.Parse(mib));
                return 0;
            }
            catch (Exception error)
            {
                Console.Error.WriteLine($"[FAIL] {error}");
                return 1;
            }
        }
        if (args is ["--verify-groups"])
        {
            await DomainFileStateVerification.RunAsync();
            await OfflineGroupStreamVerification.RunAsync();
            await GroupSenderCandidateVerification.RunAsync();
            await GroupEngineVerification.RunAsync();
            return 0;
        }
        if (args is ["--verify-ha"])
        {
            await HaProtocolVerification.RunAsync();
            return 0;
        }
        if (args is ["--verify-vault"])
        {
            await VaultWriteVerification.RunAsync();
            return 0;
        }
        if (args is ["--verify-vault-pending"])
        {
            await VaultWriteVerification.VerifyPendingWritesAsync();
            return 0;
        }
        if (args is ["--verify-vault-sizing", var previousCore])
        {
            await VaultWriteVerification.VerifyLargeHintAsync(previousCore);
            return 0;
        }
        if (args is ["--benchmark-vault", var baseline])
        {
            await VaultWriteVerification.BenchmarkAsync(baseline);
            return 0;
        }
        if (args is ["--benchmark-vault-private", var prior])
        {
            await VaultWriteVerification.BenchmarkAsync(prior, nestedReceipts: true);
            return 0;
        }
        if (args is ["--benchmark-vault-buffer", var unpooled])
        {
            await VaultWriteVerification.BenchmarkAsync(unpooled, nestedReceipts: true, sameEncoding: true);
            return 0;
        }
        if (args is ["--benchmark-vault-buffer", var largeBaseline, "--large"])
        {
            await VaultWriteVerification.BenchmarkAsync(largeBaseline, nestedReceipts: true, sameEncoding: true, rows: 1880);
            return 0;
        }
        if (args is ["--verify-synthetic-delta"] or ["--benchmark-synthetic-delta"])
        {
            await LabDeltaVerification.VerifyAsync();
            if (args[0] == "--benchmark-synthetic-delta") await LabDeltaVerification.BenchmarkAsync();
            return 0;
        }
        if (args is ["--verify-device-route"])
        {
            await MultiDeviceAccountVerification.RunAsync(routesOnly: true);
            return 0;
        }
        if (args is ["--verify-multidevice"] or ["--verify-multidevice", "--keep-scratch"])
        {
            await MultiDeviceAccountVerification.RunAsync(keepScratch: args.Length == 2);
            return 0;
        }
        // Explicit manual smoke test only; never prompt for credentials in the automated suite.
        if (args.SequenceEqual(new[] { "--verify-local-unlock" }))
        {
            var service = new Envelope.Windows.Core.Security.FallbackLocalUnlockService(
                new Envelope.Windows.Core.Security.WindowsHelloLocalUnlockService(),
                new Envelope.Windows.Core.Security.WindowsPasswordLocalUnlockService());
            var result = await service.VerifyAsync("Envelope 解锁验证测试（仅验证当前 Windows 用户，不访问应用数据）");
            Console.WriteLine($"Verification={result.Status}; Provider={result.Provider}; HResult={result.HResult:X8}");
            return result.IsVerified ? 0 : 2;
        }
        Console.WriteLine("Envelope.Windows verification harness");
        try
        {
            if (args is ["--verify-delivery"])
            {
                await DeliveryReliabilityVerification.RunAsync();
                return 0;
            }
            await HaProtocolVerification.RunAsync();
            await MultiDeviceAccountVerification.RunAsync();
            await NativeSecurityVerification.RunAsync();
            await VaultWriteVerification.RunAsync();
            IntroPayloadCodecVerification.Run();
            QrCodeVerification.Run();
            await LocalUnlockCoordinatorVerification.RunAsync();
            await LocalUnlockFallbackVerification.RunAsync();
            await AppPasscodeVerification.RunAsync();
            await ExternalLaunchRequestVerification.RunAsync();
            await DomainFileStateVerification.RunAsync();
            await DeliveryReliabilityVerification.RunAsync();
            await OfflineGroupStreamVerification.RunAsync();
            await GroupSenderCandidateVerification.RunAsync();
            await GroupEngineVerification.RunAsync();
            await NetworkingVerification.RunAsync();
            return 0;
        }
        catch (Exception error)
        {
            Console.Error.WriteLine($"[FAIL] {error}");
            return 1;
        }
    }
}
