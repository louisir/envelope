// Append only to an isolated copy of main.dart. No widget mounting or platform calls.
Map<String, Object?> decodeLabPortable(EnvelopeNative native, String encrypted) {
  final page = _EnvelopeHomePageState().._native = native;
  final backup = page._decodeAndroidLocalBackupForRestore(
    recoveryPhrase: [...List<String>.filled(23, 'abandon'), 'art'].join(' '),
    backupJson: encrypted,
  );
  return {
    'own': backup.recovered.keyId,
    'peer': backup.store.contacts.single.keyId,
    'remark': backup.store.contacts.single.remark,
    'interval': backup.autoBackupIntervalHours,
    'retention': backup.autoBackupRetentionCount,
  };
}
