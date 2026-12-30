    if ((op as String).startsWith('replace')) {
      Future<Map<String,dynamic>> state() async {
        final pending=await db.relayHa.pendingOutgoing(includeExpired:true);
        return {
          'key':page._requireAndroidIdentity().keyId,
          'contacts':(await db.getChatDirectory()).contacts.length,
          'messages':(await db.getMessages()).map((m)=>m.envelopeId).toList()..sort(),
          'pending':pending.map((row)=>row['envelope_id'] as String).toList()..sort(),
          'rows':(await db.netRows('relay_ha_outbox')).length,
          'results':(await db.netRows('relay_ha_result_outbox')).length
        };
      }
      if(op=='replaceStage'){
        final target=targets.single;
        final m=await page._saveOutgoingAndroidText(contact:target,text:'pending-$name');
        await page._markAndroidMessageDelivery(m.envelopeId,AndroidDeliveryStatus.pending,'lab offline');
        await AndroidRelayHaAdapter.stageIntent(db:db,clusterId:cfg['cluster'],senderKeyId:me.keyId,
          recipientKeyId:target.keyId,envelopeId:m.envelopeId,envelopeBase64:m.opaqueEnvelopeBase64);
        r['staged']=m.envelopeId;
      }
      r['before']=await state();
      if(op=='replaceCancel' || op=='replaceConfirm'){
        final core=page._nativeCore;
        final words=core.generateRecoveryPhrase();
        final replacement=core.recoverIdentity(displayName:'Next',recoveryPhrase:words);
        final json=replacement.identityJson;
        final fresh=core.parseContact(core.contactFromIdentityJson(json));
        _Net01.need(fresh.keyId!=me.keyId,'same key');
        r['candidate']=fresh.keyId;
        // No user interface in the instrumentation. No write on cancellation.
        if(op=='replaceConfirm'){
          _Net01.need(AndroidDbStore.labName==name && cfg['case']=='replace' &&
             RegExp(r'^[0-9a-f]{32}$').hasMatch(name),'test database');
          final dir=LabFiles.root.parent;
          _Net01.need(dir.path.endsWith('/com.iamlouis.envelope.fil05/files'),'private app');
          final vault=File('${dir.path}/$name.vault');
          _Net01.need(vault.existsSync() && !FileSystemEntity.isLinkSync(vault.path),'test vault');
          final wrapped=(await _Net01.channel.invokeMethod<Uint8List>('seal',Uint8List.fromList(
            utf8.encode(jsonEncode({'words':words,'password':databasePassword,'identity':json,'member':null})))))!;
          final tmp=File('${vault.path}.new')..createSync(exclusive:true);
          tmp.writeAsBytesSync(wrapped,flush:true);
          await db.bindLegacyReceivedCountersToIdentity(me.keyId);
          await db.clearAll();
          await db.close();
          tmp.renameSync(vault.path);
          await db.ensureOpen(() async=>databasePassword);
          page._resetAndroidIdentityRuntimeState(identity:SecureIdentityRecord(
              identityJson:json,keyId:fresh.keyId,displayName:fresh.displayName));
        }
      }
      r['after']=await state();
      return;
    }
