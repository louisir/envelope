import 'package:material_ui/material_ui.dart';

import 'app_localizations.dart';

/// Used by the Android standard settings page. Recovery never needs a file picker.
class AccountRecoveryActions extends StatelessWidget {
  const AccountRecoveryActions({
    super.key,
    required this.enabled,
    required this.hasPhrase,
    required this.onRestore,
    required this.onResume,
  });
  final bool enabled;
  final bool hasPhrase;
  final VoidCallback onRestore;
  final VoidCallback onResume;

  @override
  Widget build(BuildContext context) {
    final l10n = EnvelopeLocalizations.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(l10n.accountRecoveryHint),
        const SizedBox(height: 8),
        FilledButton.tonalIcon(
          icon: const Icon(Icons.key_outlined),
          label: Text(l10n.restoreAccountFromPhrase),
          onPressed: enabled && hasPhrase ? onRestore : null,
        ),
        TextButton.icon(
          icon: const Icon(Icons.play_arrow_outlined),
          label: Text(l10n.continueAccountRecovery),
          onPressed: enabled ? onResume : null,
        ),
      ],
    );
  }
}
