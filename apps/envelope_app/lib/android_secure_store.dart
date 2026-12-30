import 'dart:io';

import 'package:flutter/services.dart';

class AndroidSecureIdentityStore {
  static const MethodChannel _channel = MethodChannel(
    'com.iamlouis.envelope/secure_store',
  );

  bool get isSupported => Platform.isAndroid;

  Future<bool> hasIdentity() async {
    if (!isSupported) return false;
    return await _channel.invokeMethod<bool>('hasIdentity') ?? false;
  }

  Future<SecureIdentityRecord?> readIdentity() async {
    if (!isSupported) return null;
    final value = await _channel.invokeMethod<Object?>('readIdentity');
    return _decodeIdentity(value);
  }

  static SecureIdentityRecord? _decodeIdentity(Object? value) {
    if (value == null) return null;
    if (value is Map) {
      return SecureIdentityRecord.fromMap(value.cast<Object?, Object?>());
    }
    throw const SecureStoreException('secure store returned invalid identity');
  }

  /// The Android host and Dart code ship together. A missing handler or
  /// failed slot read must not trigger a fallback to separate, later reads.
  Future<({SecureIdentityRecord? identity, String? multiDeviceState})>
  readIdentitySnapshot({void Function(String, int)? onTiming}) async {
    if (!isSupported) return (identity: null, multiDeviceState: null);
    final value = await _channel.invokeMethod<Object?>(
      'readIdentitySnapshot',
      onTiming == null ? null : {'measure': true},
    );
    if (value is! Map ||
        !value.containsKey('identity') ||
        !value.containsKey('multiDeviceState')) {
      throw const SecureStoreException('secure store returned invalid snapshot');
    }
    final identity = _decodeIdentity(value['identity']);
    final state = value['multiDeviceState'] as String?;
    if (onTiming != null) {
      for (final name in const [
        'identity_slot_us',
        'identity_state_slot_us',
        'identity_key_lookup_us',
      ]) {
        final duration = value[name];
        if (duration is int && duration >= 0) onTiming(name, duration);
      }
    }
    return (identity: identity, multiDeviceState: state);
  }

  Future<SecureIdentityRecord> writeIdentity(String identityJson) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    final value = await _channel.invokeMethod<Object?>('writeIdentity', {
      'identityJson': identityJson,
    });
    if (value is Map) {
      return SecureIdentityRecord.fromMap(value.cast<Object?, Object?>());
    }
    throw const SecureStoreException('secure store did not return identity');
  }

  Future<void> clearIdentity({bool preserveRecovery = false}) async {
    if (!isSupported) return;
    await _channel.invokeMethod<void>('clearIdentity', {
      'preserveRecovery': preserveRecovery,
    });
  }

  Future<String?> readMultiDeviceState() async {
    if (!isSupported) return null;
    return _channel.invokeMethod<String>('readMultiDeviceState');
  }

  Future<void> writeMultiDeviceState(String stateJson) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    await _channel.invokeMethod<void>('writeMultiDeviceState', {
      'stateJson': stateJson,
    });
  }

  Future<String?> readAccountRecovery() async {
    if (!isSupported) return null;
    return _channel.invokeMethod<String>('readAccountRecovery');
  }

  Future<void> writeAccountRecovery(String journalJson) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    await _channel.invokeMethod<void>('writeAccountRecovery', {
      'journalJson': journalJson,
    });
  }

  Future<void> clearAccountRecovery() async {
    if (!isSupported) return;
    await _channel.invokeMethod<void>('clearAccountRecovery');
  }

  Future<String?> readChatStore() async {
    if (!isSupported) return null;
    return await _channel.invokeMethod<String?>('readChatStore');
  }

  Future<void> writeChatStore(String storeJson) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    await _channel.invokeMethod<void>('writeChatStore', {
      'storeJson': storeJson,
    });
  }

  Future<void> clearChatStore() async {
    if (!isSupported) return;
    await _channel.invokeMethod<void>('clearChatStore');
  }

  Future<String?> readSyncServiceUrl() async {
    if (!isSupported) return null;
    return await _channel.invokeMethod<String?>('readSyncServiceUrl');
  }

  Future<void> writeSyncServiceUrl(String serverUrl) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    await _channel.invokeMethod<void>('writeSyncServiceUrl', {
      'serverUrl': serverUrl,
    });
  }

  Future<AndroidAutoBackupSettings> readAutoBackupSettings() async {
    if (!isSupported) return AndroidAutoBackupSettings.defaults;
    final value = await _channel.invokeMethod<Object?>(
      'readAutoBackupSettings',
    );
    if (value is Map) {
      return AndroidAutoBackupSettings.fromMap(value.cast<Object?, Object?>());
    }
    return AndroidAutoBackupSettings.defaults;
  }

  Future<void> writeAutoBackupSettings({
    required int intervalHours,
    required int retentionCount,
  }) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    await _channel.invokeMethod<void>('writeAutoBackupSettings', {
      'intervalHours': intervalHours,
      'retentionCount': retentionCount,
    });
  }

  Future<void> writeAutoBackupLastAtUnixMs(int? lastBackupAtUnixMs) async {
    if (!isSupported) return;
    await _channel.invokeMethod<void>('writeAutoBackupLastAtUnixMs', {
      'lastBackupAtUnixMs': lastBackupAtUnixMs,
    });
  }

  Future<bool> readLocalLockEnabled() async {
    if (!isSupported) return false;
    return await _channel.invokeMethod<bool>('readLocalLockEnabled') ?? false;
  }

  Future<void> writeLocalLockEnabled(bool enabled) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    await _channel.invokeMethod<void>('writeLocalLockEnabled', {
      'enabled': enabled,
    });
  }

  Future<bool> isLocalAuthenticationAvailable() async {
    if (!isSupported) return false;
    return await _channel.invokeMethod<bool>(
          'isLocalAuthenticationAvailable',
        ) ??
        false;
  }

  Future<bool> authenticateLocalUser({
    required String title,
    String? subtitle,
  }) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    return await _channel.invokeMethod<bool>('authenticateLocalUser', {
          'title': title,
          'subtitle': subtitle,
        }) ??
        false;
  }

  Future<String> getAppSigningCertificateSha256() async {
    if (!isSupported) return '';
    return await _channel.invokeMethod<String>(
          'getAppSigningCertificateSha256',
        ) ??
        '';
  }

  Future<String> getDatabasePassword() async {
    if (!isSupported) return '';
    final value = await _channel.invokeMethod<String>('getDatabasePassword');
    if (value == null || value.isEmpty) {
      throw const SecureStoreException('Failed to generate database password');
    }
    return value;
  }

  Future<String> getDiagnosticLogDirectory() async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    final value = await _channel.invokeMethod<String>(
      'getDiagnosticLogDirectory',
    );
    if (value == null || value.trim().isEmpty) {
      throw const SecureStoreException('diagnostic log directory is empty');
    }
    return value;
  }

  Future<bool> openExternalUrl(String url) async {
    if (!isSupported) return false;
    final normalizedUrl = url.trim();
    if (normalizedUrl.isEmpty) {
      throw const SecureStoreException('No URL was provided');
    }
    return await _channel.invokeMethod<bool>('openExternalUrl', {
          'url': normalizedUrl,
        }) ??
        false;
  }

  Future<AndroidOpenLocationResult> openContainingFolder(String path) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    final normalizedPath = path.trim();
    if (normalizedPath.isEmpty) {
      throw const SecureStoreException('No folder path was provided');
    }
    final value = await _channel.invokeMethod<Object?>('openContainingFolder', {
      'path': normalizedPath,
    });
    return AndroidOpenLocationResult.fromValue(value);
  }

  Future<AndroidOpenLocationResult> openSavedFileLocation({
    String? uri,
    String? path,
    String? mime,
  }) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    final normalizedUri = uri?.trim() ?? '';
    final normalizedPath = path?.trim() ?? '';
    if (normalizedUri.isEmpty && normalizedPath.isEmpty) {
      throw const SecureStoreException('No saved file path was provided');
    }
    final value = await _channel.invokeMethod<Object?>(
      'openSavedFileLocation',
      {
        'uri': normalizedUri,
        'path': normalizedPath,
        'mime': mime?.trim() ?? '',
      },
    );
    return AndroidOpenLocationResult.fromValue(value);
  }

  Future<AndroidPickedFile?> pickOfflineEnvelopeFile() async {
    return _pickAndroidFile(
      'pickOfflineEnvelopeFile',
      invalidMessage: 'offline envelope picker returned invalid file',
    );
  }

  Future<AndroidPickedFile?> pickLocalBackupFile() async {
    return _pickAndroidFile(
      'pickLocalBackupFile',
      invalidMessage: 'local backup picker returned invalid file',
    );
  }

  Future<AndroidPickedFile?> pickFileForSealing() async {
    return _pickAndroidFile(
      'pickFileForSealing',
      invalidMessage: 'file picker returned invalid file',
    );
  }

  Future<AndroidPickedFile?> _pickAndroidFile(
    String method, {
    required String invalidMessage,
  }) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    final Object? value;
    try {
      value = await _channel.invokeMethod<Object?>(method);
    } on PlatformException catch (error) {
      final message = _androidFilePlatformErrorMessage(error);
      if (message != null) {
        throw SecureStoreException(message);
      }
      rethrow;
    }
    if (value == null) return null;
    if (value is Map) {
      return AndroidPickedFile.fromMap(value.cast<Object?, Object?>());
    }
    throw SecureStoreException(invalidMessage);
  }

  static String? _androidFilePlatformErrorMessage(PlatformException error) {
    final message = error.message?.trim();
    final fallback = switch (error.code) {
      'ENVELOPE_FILE_PICKER_UNAVAILABLE' =>
        '未找到可用的系统文件选择器。请启用/安装文件管理器，或改用 base64 粘贴导入。',
      'ENVELOPE_FILE_PICKER_BUSY' => '文件选择器已在运行。',
      'ENVELOPE_FILE_PICKER_EMPTY' => '未选择文件。',
      'ENVELOPE_FILE_IO' => '文件读取失败。',
      _ => null,
    };
    if (fallback != null) {
      return message == null || message.isEmpty ? fallback : message;
    }

    final details = error.details?.toString() ?? '';
    final combined = '$message\n$details';
    if (error.code == 'ENVELOPE_SECURE_STORE' &&
        combined.contains('No Activity found') &&
        combined.contains('android.intent.action.OPEN_DOCUMENT')) {
      return '未找到可用的系统文件选择器。请启用/安装文件管理器，或改用 base64 粘贴导入。';
    }
    return null;
  }

  Future<Uint8List> readPickedFileChunk({
    required String uri,
    required int offset,
    required int length,
  }) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    final Uint8List? value;
    try {
      value = await _channel.invokeMethod<Uint8List>('readPickedFileChunk', {
        'uri': uri,
        'offset': offset,
        'length': length,
      });
    } on PlatformException catch (error) {
      final message = _androidFilePlatformErrorMessage(error);
      if (message != null) {
        throw SecureStoreException(message);
      }
      rethrow;
    }
    if (value == null) {
      throw const SecureStoreException('file chunk reader returned null');
    }
    return value;
  }

  Future<AndroidSavedFile> saveReceivedFile({
    required String name,
    required String mime,
    required Uint8List bytes,
  }) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    final value = await _channel.invokeMethod<Object?>('saveReceivedFile', {
      'name': name,
      'mime': mime,
      'bytes': bytes,
    });
    if (value is Map) {
      return AndroidSavedFile.fromMap(value.cast<Object?, Object?>());
    }
    throw const SecureStoreException('saveReceivedFile returned invalid file');
  }

  Future<AndroidSavedFile> saveSealedEnvelopeFile({
    required String name,
    required Uint8List bytes,
  }) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    final value = await _channel.invokeMethod<Object?>(
      'saveSealedEnvelopeFile',
      {'name': name, 'bytes': bytes},
    );
    if (value is Map) {
      return AndroidSavedFile.fromMap(value.cast<Object?, Object?>());
    }
    throw const SecureStoreException(
      'saveSealedEnvelopeFile returned invalid file',
    );
  }

  Future<AndroidSavedFile> createSavedFile({
    required String name,
    required String mime,
    required String childDir,
  }) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    final value = await _channel.invokeMethod<Object?>('createSavedFile', {
      'name': name,
      'mime': mime,
      'childDir': childDir,
    });
    if (value is Map) {
      return AndroidSavedFile.fromMap(value.cast<Object?, Object?>());
    }
    throw const SecureStoreException('createSavedFile returned invalid file');
  }

  Future<void> appendSavedFileBytes({
    required String uri,
    required Uint8List bytes,
  }) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    await _channel.invokeMethod<void>('appendSavedFileBytes', {
      'uri': uri,
      'bytes': bytes,
    });
  }

  Future<AndroidSavedFile> finishSavedFile({
    required AndroidSavedFile file,
    required int bytes,
  }) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    final value = await _channel.invokeMethod<Object?>('finishSavedFile', {
      'name': file.name,
      'mime': file.mime,
      'uri': file.uri,
      'displayPath': file.displayPath,
      'bytes': bytes,
    });
    if (value is Map) {
      return AndroidSavedFile.fromMap(value.cast<Object?, Object?>());
    }
    throw const SecureStoreException('finishSavedFile returned invalid file');
  }

  Future<void> openSavedFile({String? uri, String? path, String? mime}) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    final normalizedUri = uri?.trim() ?? '';
    final normalizedPath = path?.trim() ?? '';
    if (normalizedUri.isEmpty && normalizedPath.isEmpty) {
      throw const SecureStoreException('No saved file path was provided');
    }
    await _channel.invokeMethod<void>('openSavedFile', {
      'uri': normalizedUri,
      'path': normalizedPath,
      'mime': mime?.trim() ?? '',
    });
  }

  Future<AndroidSavedFilePreview?> loadSavedFilePreview({
    String? uri,
    String? path,
    String? mime,
    int maxSize = 512,
  }) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    final normalizedUri = uri?.trim() ?? '';
    final normalizedPath = path?.trim() ?? '';
    if (normalizedUri.isEmpty && normalizedPath.isEmpty) {
      return null;
    }
    final value = await _channel.invokeMethod<Object?>('loadSavedFilePreview', {
      'uri': normalizedUri,
      'path': normalizedPath,
      'mime': mime?.trim() ?? '',
      'maxSize': maxSize,
    });
    if (value == null) return null;
    if (value is Map) {
      return AndroidSavedFilePreview.fromMap(value.cast<Object?, Object?>());
    }
    throw const SecureStoreException(
      'loadSavedFilePreview returned invalid preview',
    );
  }

  Future<AndroidClearEnvelopeCacheResult> clearEnvelopeCache() async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    final value = await _channel.invokeMethod<Object?>('clearEnvelopeCache');
    if (value is Map) {
      return AndroidClearEnvelopeCacheResult.fromMap(
        value.cast<Object?, Object?>(),
      );
    }
    return const AndroidClearEnvelopeCacheResult(
      receivedDeleted: 0,
      sealedDeleted: 0,
    );
  }

  Future<bool> deleteSavedFile({String? uri, String? path}) async {
    if (!isSupported) {
      throw const SecureStoreException('Android secure store is unavailable');
    }
    final normalizedUri = uri?.trim() ?? '';
    final normalizedPath = path?.trim() ?? '';
    if (normalizedUri.isEmpty && normalizedPath.isEmpty) {
      return false;
    }
    return await _channel.invokeMethod<bool>('deleteSavedFile', {
          'uri': normalizedUri,
          'path': normalizedPath,
        }) ??
        false;
  }

  Future<int> pruneSavedFiles({
    required String childDir,
    required String prefix,
    required int keep,
    String? preserve,
  }) async {
    if (!isSupported) return 0;
    return await _channel.invokeMethod<int>('pruneSavedFiles', {
          'childDir': childDir,
          'prefix': prefix,
          'keep': keep,
          'preserve': ?preserve,
        }) ??
        0;
  }
}

class AndroidPickedFile {
  const AndroidPickedFile({
    required this.name,
    required this.mime,
    required this.uri,
    required this.sizeBytes,
  });

  final String name;
  final String mime;
  final String uri;
  final int? sizeBytes;

  factory AndroidPickedFile.fromMap(Map<Object?, Object?> value) {
    final uri = value['uri']?.toString() ?? '';
    if (uri.isEmpty) {
      throw const SecureStoreException('file picker returned invalid uri');
    }
    final rawSize = value['size'];
    final size = rawSize is num ? rawSize.toInt() : null;
    return AndroidPickedFile(
      name: value['name']?.toString() ?? 'file',
      mime: value['mime']?.toString() ?? 'application/octet-stream',
      uri: uri,
      sizeBytes: size == null || size < 0 ? null : size,
    );
  }
}

class AndroidSavedFile {
  const AndroidSavedFile({
    required this.name,
    required this.mime,
    required this.uri,
    required this.displayPath,
    required this.bytes,
  });

  final String name;
  final String mime;
  final String uri;
  final String displayPath;
  final int bytes;

  factory AndroidSavedFile.fromMap(Map<Object?, Object?> value) {
    return AndroidSavedFile(
      name: value['name']?.toString() ?? 'file',
      mime: value['mime']?.toString() ?? 'application/octet-stream',
      uri: value['uri']?.toString() ?? '',
      displayPath: value['displayPath']?.toString() ?? '',
      bytes: (value['bytes'] as num?)?.toInt() ?? 0,
    );
  }
}

class AndroidSavedFilePreview {
  const AndroidSavedFilePreview({
    required this.bytes,
    required this.mime,
    required this.width,
    required this.height,
  });

  final Uint8List bytes;
  final String mime;
  final int width;
  final int height;

  factory AndroidSavedFilePreview.fromMap(Map<Object?, Object?> value) {
    final bytes = value['bytes'];
    if (bytes is! Uint8List || bytes.isEmpty) {
      throw const SecureStoreException('preview returned invalid bytes');
    }
    return AndroidSavedFilePreview(
      bytes: bytes,
      mime: value['mime']?.toString() ?? 'image/jpeg',
      width: (value['width'] as num?)?.toInt() ?? 0,
      height: (value['height'] as num?)?.toInt() ?? 0,
    );
  }
}

class AndroidClearEnvelopeCacheResult {
  const AndroidClearEnvelopeCacheResult({
    required this.receivedDeleted,
    required this.sealedDeleted,
  });

  final int receivedDeleted;
  final int sealedDeleted;

  factory AndroidClearEnvelopeCacheResult.fromMap(Map<Object?, Object?> value) {
    return AndroidClearEnvelopeCacheResult(
      receivedDeleted: (value['receivedDeleted'] as num?)?.toInt() ?? 0,
      sealedDeleted: (value['sealedDeleted'] as num?)?.toInt() ?? 0,
    );
  }
}

class AndroidAutoBackupSettings {
  const AndroidAutoBackupSettings({
    required this.intervalHours,
    required this.retentionCount,
    required this.lastBackupAtUnixMs,
  });

  static const defaults = AndroidAutoBackupSettings(
    intervalHours: 24,
    retentionCount: 7,
    lastBackupAtUnixMs: null,
  );

  final int intervalHours;
  final int retentionCount;
  final int? lastBackupAtUnixMs;

  bool get enabled => intervalHours > 0;

  factory AndroidAutoBackupSettings.fromMap(Map<Object?, Object?> value) {
    final rawInterval =
        (value['intervalHours'] as num?)?.toInt() ?? defaults.intervalHours;
    final rawRetention =
        (value['retentionCount'] as num?)?.toInt() ?? defaults.retentionCount;
    final rawLast = (value['lastBackupAtUnixMs'] as num?)?.toInt();
    return AndroidAutoBackupSettings(
      intervalHours: rawInterval < 0 ? 0 : rawInterval,
      retentionCount: rawRetention <= 0
          ? defaults.retentionCount
          : rawRetention,
      lastBackupAtUnixMs: rawLast == null || rawLast <= 0 ? null : rawLast,
    );
  }
}

class AndroidOpenLocationResult {
  const AndroidOpenLocationResult({
    required this.status,
    required this.method,
    required this.folderPath,
  });

  final String status;
  final String method;
  final String folderPath;

  bool get openedDirectly => status == 'openedDirectly';
  bool get openedPickerAtFolder => status == 'openedPickerAtFolder';
  bool get unavailable => status == 'unavailable';

  factory AndroidOpenLocationResult.fromValue(Object? value) {
    if (value == null) {
      return const AndroidOpenLocationResult(
        status: 'openedDirectly',
        method: 'unknown',
        folderPath: '',
      );
    }
    if (value is Map) {
      final map = value.cast<Object?, Object?>();
      return AndroidOpenLocationResult(
        status: map['status']?.toString() ?? 'openedDirectly',
        method: map['method']?.toString() ?? 'unknown',
        folderPath: map['folderPath']?.toString() ?? '',
      );
    }
    return AndroidOpenLocationResult(
      status: value.toString().isEmpty ? 'openedDirectly' : value.toString(),
      method: 'unknown',
      folderPath: '',
    );
  }
}

class SecureIdentityRecord {
  const SecureIdentityRecord({
    required this.identityJson,
    required this.keyId,
    required this.displayName,
  });

  final String identityJson;
  final String keyId;
  final String displayName;

  factory SecureIdentityRecord.fromMap(Map<Object?, Object?> value) {
    return SecureIdentityRecord(
      identityJson: value['identityJson']?.toString() ?? '',
      keyId: value['keyId']?.toString() ?? '',
      displayName: value['displayName']?.toString() ?? '',
    );
  }

  String get label {
    if (displayName.isEmpty && keyId.isEmpty) return '已保存身份';
    if (displayName.isEmpty) return keyId;
    if (keyId.isEmpty) return displayName;
    return '$displayName / $keyId';
  }
}

class SecureStoreException implements Exception {
  const SecureStoreException(this.message);

  final String message;

  @override
  String toString() => message;
}
