import 'package:envelope_app/android_secure_store.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

class _SupportedStore extends AndroidSecureIdentityStore {
  @override
  bool get isSupported => true;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  group('secure identity snapshot', () {
    const channel = MethodChannel('com.iamlouis.envelope/secure_store');
    const identity = {
      'identityJson': '{"test":true}',
      'keyId': 'sample-id',
      'displayName': 'sample',
    };
    final store = _SupportedStore();
    final messenger =
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    final calls = <MethodCall>[];
    late Object? response;

    setUp(() {
      calls.clear();
      response = null;
      messenger.setMockMethodCallHandler(channel, (call) async {
        calls.add(call);
        if (response is Exception) throw response!;
        return response;
      });
    });
    tearDown(() => messenger.setMockMethodCallHandler(channel, null));

    test('one call per pair and no value retained across reads', () async {
      for (final first in [identity, null]) {
        for (final second in ['{"version":1}', null]) {
          response = {'identity': first, 'multiDeviceState': second};
          final result = await store.readIdentitySnapshot();
          expect(result.identity?.identityJson, first?['identityJson']);
          expect(result.identity?.keyId, first?['keyId']);
          expect(result.identity?.displayName, first?['displayName']);
          expect(result.multiDeviceState, second);
        }
      }
      expect(calls, hasLength(4));
      expect(calls.map((e) => e.method), everyElement('readIdentitySnapshot'));
      expect(calls.map((e) => e.arguments), everyElement(isNull));
    });

    test(
      'only requested, nonnegative duration fields reach diagnostics',
      () async {
        response = {
          'identity': identity,
          'multiDeviceState': '{}',
          'identity_slot_us': 200,
          'identity_state_slot_us': 125,
          'identity_key_lookup_us': 30,
          'unknown': 42,
        };
        final timings = <String, int>{};
        await store.readIdentitySnapshot(
          onTiming: (key, value) {
            timings[key] = value;
          },
        );
        expect(calls.single.arguments, {'measure': true});
        expect(timings, {
          'identity_slot_us': 200,
          'identity_state_slot_us': 125,
          'identity_key_lookup_us': 30,
        });
        timings.clear();
        response = {
          'identity': identity,
          'multiDeviceState': null,
          'identity_slot_us': -1,
          'identity_state_slot_us': 'unexpected',
        };
        await store.readIdentitySnapshot(
          onTiming: (key, value) {
            timings[key] = value;
          },
        );
        expect(timings, isEmpty);
      },
    );

    test(
      'missing, failed and malformed replies never retry individual slots',
      () async {
        for (final (invalid, failure) in <(Object?, Matcher)>[
          (null, isA<SecureStoreException>()),
          ({'identity': identity}, isA<SecureStoreException>()),
          ({'multiDeviceState': '{}'}, isA<SecureStoreException>()),
          (
            {'identity': 'broken', 'multiDeviceState': '{}'},
            isA<SecureStoreException>(),
          ),
          ({'identity': identity, 'multiDeviceState': 2}, isA<TypeError>()),
          (
            PlatformException(code: 'ENVELOPE_SECURE_STORE'),
            isA<PlatformException>(),
          ),
          (MissingPluginException(), isA<MissingPluginException>()),
        ]) {
          calls.clear();
          response = invalid;
          await expectLater(store.readIdentitySnapshot(), throwsA(failure));
          expect(calls.single.method, 'readIdentitySnapshot');
        }
      },
    );

    test('legacy independent APIs remain available', () async {
      response = identity;
      expect((await store.readIdentity())!.keyId, 'sample-id');
      response = '{}';
      expect(await store.readMultiDeviceState(), '{}');
      expect(calls.map((e) => e.method), [
        'readIdentity',
        'readMultiDeviceState',
      ]);
    });
  });

  test('AndroidPickedFile parses URI metadata without eager bytes', () {
    final file = AndroidPickedFile.fromMap({
      'name': 'video.mp4',
      'mime': 'video/mp4',
      'uri': 'content://media/video/1',
      'size': 123456,
    });

    expect(file.name, 'video.mp4');
    expect(file.mime, 'video/mp4');
    expect(file.uri, 'content://media/video/1');
    expect(file.sizeBytes, 123456);
  });

  test('AndroidPickedFile rejects missing URI', () {
    expect(
      () => AndroidPickedFile.fromMap({'name': 'file.bin'}),
      throwsA(isA<SecureStoreException>()),
    );
  });

  test('AndroidOpenLocationResult parses picker fallback result', () {
    final result = AndroidOpenLocationResult.fromValue({
      'status': 'openedPickerAtFolder',
      'method': 'documentTree',
      'folderPath': '/storage/emulated/0/Download/Envelope/sealed',
    });

    expect(result.openedPickerAtFolder, isTrue);
    expect(result.openedDirectly, isFalse);
    expect(result.method, 'documentTree');
    expect(result.folderPath, '/storage/emulated/0/Download/Envelope/sealed');
  });

  test('AndroidOpenLocationResult parses unavailable result', () {
    final result = AndroidOpenLocationResult.fromValue({
      'status': 'unavailable',
      'method': 'none',
      'folderPath': '/storage/emulated/0/Download/Envelope/received',
    });

    expect(result.unavailable, isTrue);
    expect(result.openedDirectly, isFalse);
    expect(result.openedPickerAtFolder, isFalse);
    expect(result.method, 'none');
    expect(result.folderPath, '/storage/emulated/0/Download/Envelope/received');
  });

  test('AndroidSavedFilePreview parses preview bytes', () {
    final preview = AndroidSavedFilePreview.fromMap({
      'bytes': Uint8List.fromList([1, 2, 3]),
      'mime': 'image/jpeg',
      'width': 320,
      'height': 180,
    });

    expect(preview.bytes, [1, 2, 3]);
    expect(preview.mime, 'image/jpeg');
    expect(preview.width, 320);
    expect(preview.height, 180);
  });

  test('AndroidClearEnvelopeCacheResult parses deleted counts', () {
    final result = AndroidClearEnvelopeCacheResult.fromMap({
      'receivedDeleted': 2,
      'sealedDeleted': 3,
    });

    expect(result.receivedDeleted, 2);
    expect(result.sealedDeleted, 3);
  });

  test('AndroidAutoBackupSettings parses defaults and saved values', () {
    final defaults = AndroidAutoBackupSettings.fromMap({});
    expect(defaults.intervalHours, 24);
    expect(defaults.retentionCount, 7);
    expect(defaults.lastBackupAtUnixMs, isNull);

    final saved = AndroidAutoBackupSettings.fromMap({
      'intervalHours': 6,
      'retentionCount': 14,
      'lastBackupAtUnixMs': 1783500000000,
    });
    expect(saved.enabled, isTrue);
    expect(saved.intervalHours, 6);
    expect(saved.retentionCount, 14);
    expect(saved.lastBackupAtUnixMs, 1783500000000);
  });
}
