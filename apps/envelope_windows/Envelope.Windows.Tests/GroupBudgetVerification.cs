using Envelope.Windows.Core.Application;
using Envelope.Windows.Core.Diagnostics;
using Envelope.Windows.Core.Domain;
using Envelope.Windows.Core.Files;
using Envelope.Windows.Core.Models;
using Envelope.Windows.Core.Native;

namespace Envelope.Windows.Tests;

internal static class GroupBudgetVerification
{
    // Record the stage boundary without writing hundreds of megabytes per retry.
    private sealed class Observer : IClientStateStore
    {
        public readonly List<int> Saves = [];
        public Task<WindowsClientState> LoadAsync(CancellationToken token = default) =>
            Task.FromResult(new WindowsClientState());
        public Task SaveAsync(WindowsClientState state, CancellationToken token = default)
        {
            Saves.Add(state.PendingEnvelopes.Count);
            return Task.CompletedTask;
        }
        public Task ClearAsync(CancellationToken token = default) => Task.CompletedTask;
    }

    private static void Check(bool condition, string label)
    {
        if (!condition) throw new InvalidOperationException(label);
    }

    public static async Task RunAsync()
    {
        foreach (var policy in new[] { GroupPolicy.Normal, GroupPolicy.Verified, GroupPolicy.Consensus })
            await VerifyAsync(policy, policy == GroupPolicy.Normal ? 2 : policy == GroupPolicy.Verified ? 4 : 8);
    }

    private static async Task VerifyAsync(GroupPolicy policy, int count)
    {
        var root = Directory.CreateTempSubdirectory("Envelope-GroupBudget-");
        try
        {
            var native = new EnvelopeNativeClient();
            var paths = new EnvelopePaths(Path.Combine(root.FullName, "profile"), Path.Combine(root.FullName, "local"));
            var store = new Observer();
            await using var engine = new EnvelopeClientEngine(native, store, paths,
                new DiagnosticLogService(paths.Logs), null, null, null);
            await engine.InitializeAsync();
            var state = engine.State;
            Check(string.IsNullOrWhiteSpace(state.Settings.SyncServiceUrl), "no relay");
            var owner = native.RecoverIdentity("owner", native.GenerateRecoveryPhrase());
            state.Identity = SecureIdentityRecord.FromSummary(owner);
            var group = new GroupRecord("grp-budget", "budget", owner.KeyId, policy, 1, 1000, 1000, "seed", true);
            state.Groups.Add(group);
            for (var i = 0; i <= count; i++)
            {
                var user = i == 0 ? owner : native.RecoverIdentity($"user-{i}", native.GenerateRecoveryPhrase());
                state.GroupMembers.Add(new GroupMemberRecord(group.GroupId, user.KeyId, user.DisplayName,
                    native.ContactFromIdentity(user.IdentityJson), i == 0 ? GroupRole.Owner : GroupRole.Member,
                    GroupMemberStatus.Active, GroupTrustState.Verified, 1000, JoinedAtUnixMs: 1000));
            }
            var members = state.GroupMembers.ToArray();
            const long limit = 256L * 1024 * 1024;
            int chunks = 32 / count;
            long exact = (limit / count - (chunks + 1) * 128L * 1024) / 2;
            var path = Path.Combine(root.FullName, "test.bin");
            using (var stream = File.Create(path)) stream.SetLength(exact + 1);
            store.Saves.Clear();
            try
            {
                await engine.SendGroupFileAsync(group.GroupId, path);
                throw new InvalidOperationException("oversize accepted");
            }
            catch (InvalidOperationException e) when (e.Message.Contains("超过 256 MiB", StringComparison.Ordinal)) { }
            Check(store.Saves.Count == 0 && state.PendingEnvelopes.Count == 0 && state.Messages.Count == 0 &&
                  state.Groups.Single() == group && members.SequenceEqual(state.GroupMembers), "partial oversize stage");
            using (var stream = File.OpenWrite(path)) stream.SetLength(exact);
            var message = await engine.SendGroupFileAsync(group.GroupId, path);
            var children = state.PendingEnvelopes;
            var expected = (chunks + 1) * count;
            Check(store.Saves.Contains(expected) && store.Saves.All(n => n == 0 || n == expected) &&
                  children.Count == expected && children.Select(x => x.EnvelopeId).Distinct().Count() == expected &&
                  children.All(x => x.LogicalMessageId == message.LogicalMessageId && x.ChildCount == expected &&
                                    x.DeliveryState != DeliveryState.Delivered) &&
                  children.Select(x => x.ChildIndex).Order().SequenceEqual(Enumerable.Range(0, expected)), "partial stage");
            Check(state.Messages.Single().DeliveryState != DeliveryState.Delivered &&
                  members.Skip(1).All(m => children.Count(x => x.RecipientKeyId == m.KeyId) == chunks + 1),
                  "false delivery or missing children");
            var bytes = children.Sum(x => (long)x.EnvelopeBase64.Length);
            Check(bytes > 0 && bytes <= limit, "encoded bytes");
            Console.WriteLine($"[PASS] {policy} recipients={count} rejected={exact+1} accepted={exact} estimated={limit} encoded={bytes} children={expected}");
        }
        finally
        {
            if (root.Parent?.FullName == new DirectoryInfo(Path.GetTempPath()).FullName.TrimEnd(Path.DirectorySeparatorChar)
                && root.Name.StartsWith("Envelope-GroupBudget-", StringComparison.Ordinal))
                root.Delete(true);
        }
    }
}
