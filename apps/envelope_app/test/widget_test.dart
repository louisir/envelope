import 'package:flutter_test/flutter_test.dart';
import 'package:envelope_app/main.dart';
import 'package:material_ui/material_ui.dart';

void main() {
  test('startup only refreshes the CLI store for opted-in desktop shells', () {
    const enabled = EnvelopeHomePage(autoRefresh: true);
    const disabled = EnvelopeHomePage(autoRefresh: false);
    expect(enabled.shouldRefreshCliOnStartup(isAndroid: true), isFalse);
    expect(enabled.shouldRefreshCliOnStartup(isAndroid: false), isTrue);
    expect(disabled.shouldRefreshCliOnStartup(isAndroid: true), isFalse);
    expect(disabled.shouldRefreshCliOnStartup(isAndroid: false), isFalse);
  });

  testWidgets('renders Envelope shell', (tester) async {
    await tester.pumpWidget(const EnvelopeApp(autoRefresh: false));
    await tester.pumpAndSettle();

    expect(find.text('Envelope'), findsOneWidget);
    expect(find.text('本地消息'), findsOneWidget);
  });

  testWidgets('message input has no placeholder text', (tester) async {
    await tester.pumpWidget(const EnvelopeApp(autoRefresh: false));
    await tester.pumpAndSettle();

    expect(find.text('输入要发送的端到端加密消息'), findsNothing);
    expect(find.text('你好，来自Envelope Android。'), findsNothing);
  });

  testWidgets('Chinese Material labels follow the selected app locale', (
    tester,
  ) async {
    final platform = tester.binding.platformDispatcher;
    platform.localesTestValue = const [Locale('zh', 'CN')];
    addTearDown(platform.clearLocalesTestValue);
    await tester.pumpWidget(const EnvelopeApp(autoRefresh: false));
    await tester.pumpAndSettle();

    final context = tester.element(find.byType(EnvelopeHomePage));
    expect(Localizations.localeOf(context).languageCode, 'zh');
    expect(MaterialLocalizations.of(context).okButtonLabel, '确定');
  });
}
