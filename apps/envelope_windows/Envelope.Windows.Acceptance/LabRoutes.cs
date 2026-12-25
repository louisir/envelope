using System.Text.Json;

namespace Envelope.Windows.Acceptance;

// Address reservations in the private test harness only. Business membership
// and the signatures authorizing it are verified by the normal HA client.
internal static class LabRoutes
{
    internal static bool IsOrigin(Uri uri)
    {
        if (!uri.IsAbsoluteUri || uri.Scheme != Uri.UriSchemeHttps || uri.Host != "127.0.0.1" ||
            uri.Port is not (38443 or 38444 or >= 38447 and <= 38546)) return false;
        var expected = $"https://127.0.0.1:{uri.Port}";
        return uri.OriginalString == expected || uri.OriginalString == expected + "/";
    }

    internal static HashSet<Uri> Parse(JsonElement values)
    {
        var origins = new HashSet<Uri>();
        foreach (var value in values.EnumerateArray())
        {
            if (!Uri.TryCreate(value.GetString(), UriKind.Absolute, out var uri) ||
                !IsOrigin(uri) || !origins.Add(uri))
                throw new InvalidDataException("lab_origin");
        }
        if (origins.Count < 2) throw new InvalidDataException("lab_origins");
        return origins;
    }

    internal static int OutagePort(int port) => port switch
    {
        38443 => 38445,
        38444 => 38446,
        >= 38447 and <= 38546 => port + 100,
        _ => throw new InvalidDataException("local_n3_port"),
    };
}
