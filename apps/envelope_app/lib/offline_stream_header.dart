/// The platform writers use LF or CRLF. Match the complete first line only,
/// without decoding arbitrary ciphertext or normalizing the remaining bytes.
bool hasOfflineStreamHeader(List<int> prefix, String magic) {
  final n = magic.length;
  if (prefix.length <= n) return false;
  for (var i = 0; i < n; i++) {
    if (prefix[i] != magic.codeUnitAt(i)) return false;
  }
  return prefix[n] == 10 ||
      (prefix[n] == 13 && prefix.length > n + 1 && prefix[n + 1] == 10);
}
