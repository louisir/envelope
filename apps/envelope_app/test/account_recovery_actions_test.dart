import 'package:envelope_app/account_recovery_actions.dart';
import 'package:material_ui/material_ui.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  testWidgets(
    'standard recovery accepts a phrase without a backup; resume does not need the phrase',
    (tester) async {
      var restored = 0;
      var resumed = 0;
      Future<void> render({required bool hasPhrase, bool enabled = true}) =>
          tester.pumpWidget(
            MaterialApp(
              home: Scaffold(
                body: AccountRecoveryActions(
                  enabled: enabled,
                  hasPhrase: hasPhrase,
                  onRestore: () => restored++,
                  onResume: () => resumed++,
                ),
              ),
            ),
          );
      await render(hasPhrase: false);
      await tester.tap(find.text('使用恢复词恢复账户'));
      expect(restored, 0);
      await tester.tap(find.text('继续上次账户恢复'));
      expect(resumed, 1);
      await render(hasPhrase: true);
      await tester.tap(find.text('使用恢复词恢复账户'));
      expect(restored, 1);
      expect(find.textContaining('无需备份文件'), findsOneWidget);
      await render(hasPhrase: true, enabled: false);
      await tester.tap(find.text('使用恢复词恢复账户'));
      await tester.tap(find.text('继续上次账户恢复'));
      expect(restored, 1);
      expect(resumed, 1);
    },
  );
}
