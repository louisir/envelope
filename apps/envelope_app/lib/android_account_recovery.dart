import 'dart:convert';

import 'android_multi_device.dart';

/// The journal must be encrypted independently of the active identity. It is
/// deliberately retained while the old local account is replaced.
class AndroidAccountRecovery {
  AndroidAccountRecovery({
    required this.native,
    required this.request,
    required this.readJournal,
    required this.writeJournal,
    required this.clearJournal,
    required this.install,
  });

  final MultiDeviceNative native;
  final MultiDeviceRequest request;
  final Future<String?> Function() readJournal;
  final Future<void> Function(String) writeJournal;
  final Future<void> Function() clearJournal;
  final Future<void> Function(AndroidMultiDeviceState) install;

  Future<AndroidMultiDeviceState> restore({
    String? rootIdentityJson,
    String displayName = 'Android',
  }) async {
    final saved = await readJournal();
    late AndroidMultiDeviceState state;
    var phase = 'preparing';
    if (saved != null) {
      final journal = multiDeviceMap(jsonDecode(saved));
      if (journal['version'] != 1 ||
          ![
            'preparing',
            'installing',
            'installed',
          ].contains(journal['phase'])) {
        throw const FormatException('Unsupported account recovery journal');
      }
      phase = journal['phase'] as String;
      state = AndroidMultiDeviceState.fromJson(journal['state'] as String);
      if (rootIdentityJson != null &&
          multiDeviceMap(
                multiDeviceMap(jsonDecode(rootIdentityJson))['public'],
              )['key_id'] !=
              multiDeviceMap(
                multiDeviceMap(jsonDecode(state.rootIdentityJson!))['public'],
              )['key_id']) {
        throw StateError('请先继续完成上次账户恢复，不能覆盖尚未完成的恢复。');
      }
    } else {
      if (rootIdentityJson == null) throw StateError('没有待继续的账户恢复。');
      state = AndroidMultiDevice.generate(
        native: native,
        displayName: displayName,
        rootIdentityJson: rootIdentityJson,
      );
    }
    Future<void> save() => writeJournal(
      jsonEncode({'version': 1, 'phase': phase, 'state': state.toJson()}),
    );

    if (phase == 'preparing') {
      await save(); // Persist the independent device before any network effect.
      final client = AndroidMultiDevice(
        state: state,
        native: native,
        request: request,
        save: (_) => save(),
      );
      await client.initializePrimary();
      phase = 'installing';
      await save(); // Never clear the active account before reliable publication.
    }
    if (phase == 'installing') {
      await install(state);
      phase = 'installed';
      await save();
    }
    await clearJournal();
    return state;
  }
}
