// The harness copies the four source files from the pinned tag into prior/.
import 'dart:io';
import 'package:flutter_test/flutter_test.dart';
import 'package:envelope_app/prior/android_db_store.dart' as prior;
import 'package:envelope_app/prior/android_chat_store.dart' as old;
import 'package:envelope_app/android_db_store.dart';
import 'package:envelope_app/android_chat_store.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:path/path.dart' as p;

void main() {
  sqfliteFfiInit();
  test('old source writes populated schema 15, current source reopens without data loss', () async {
    final dir = await Directory.systemTemp.createTemp('envelope-old-schema-');
    final first = prior.AndroidDbStore.forTesting(
      databaseFactory:databaseFactoryFfi, databaseDirectory:dir.path,
    );
    final current = AndroidDbStore.forTesting(
      databaseFactory:databaseFactoryFfi, databaseDirectory:dir.path,
    );
    const peer = '{"key_id":"other","display_name":"Peer"}';
    const password = 'test-only-unencrypted';
    final now = DateTime.now().millisecondsSinceEpoch;
    try {
      await first.init(password);
      await first.upsertContact(const old.AndroidContactRecord(
        keyId:'other',displayName:'Peer',contactJson:peer,remark:'旧备注',
      ));
      await first.addMessage(old.AndroidMessageRecord(
        envelopeId:'read-later',conversationId:'other',direction:'incoming',
        peerKeyId:'other',peerDisplayName:'Peer',createdAtUnixMs:now,
        messageCounter:1,text:'旧未读',opaqueEnvelopeBase64:'AQID',isRead:false,
      ),recipientIdentityKeyId:'self');
      await first.stageOutboundEnvelopeBatch(
        logicalMessage:old.AndroidMessageRecord(
          envelopeId:'old',conversationId:'other',direction:'outgoing',
          peerKeyId:'other',peerDisplayName:'Peer',createdAtUnixMs:now+1,
          messageCounter:2,text:'旧待发',opaqueEnvelopeBase64:'AQIE',
          deliveryStatus:old.AndroidDeliveryStatus.pending,
        ),
        children:[prior.AndroidPendingEnvelopeRecord(
          envelopeId:'old',logicalMessageId:'old',recipientKeyId:'other',
          recipientDisplayName:'Peer',recipientContactJson:peer,
          envelopeBase64:'AQIE',createdAtUnixMs:now+1,childIndex:0,childCount:1,
        )],
      );
      for (final kind in ['normal','verified','consensus']) {
        final id='grp-$kind';
        await first.upsertGroup(old.AndroidGroupRecord(
          groupId:id,name:kind,ownerKeyId:'self',policy:kind,epoch:1,
          createdAtUnixMs:now,updatedAtUnixMs:now,
        ));
        await first.upsertGroupMember(old.AndroidGroupMemberRecord(
          groupId:id,keyId:'other',displayName:'Peer',contactJson:peer,
          role:'member',status:'active',trustState:'verified',updatedAtUnixMs:now,
        ));
        await first.addGroupEvent(old.AndroidGroupEventRecord(
          groupId:id,eventId:'evt-$kind',epoch:1,type:'group_invite',actorKeyId:'self',
          createdAtUnixMs:now,payloadJson:'{}',
        ));
      }
      await first.close();
      final file = File(p.join(dir.path,'envelope_chat_secure.db'));
      final backup = await file.copy(p.join(dir.path,'before.db'));
      expect(await backup.length(),greaterThan(0));
      for (var pass=0; pass<3; pass++) {
        await current.init(password);
        final raw = await databaseFactoryFfi.openDatabase(file.path);
        expect(await raw.getVersion(),15);
        expect((await raw.rawQuery('PRAGMA quick_check')).single.values.single,'ok');
        expect((await current.getContacts()).single.remark,'旧备注');
        final messages=await current.getMessages();
        expect(messages.singleWhere((m)=>m.text=='旧未读').isRead,pass==2);
        expect(messages.singleWhere((m)=>m.text=='旧待发').envelopeId,'old');
        expect(messages.length,pass==2 ? 3 : 2);
        final queued=(await current.getPendingEnvelopes()).single;
        expect(queued.envelopeBase64,'AQIE');
        expect(queued.envelopeId,'old');
        expect((await current.getGroups()).map((g)=>g.policy),unorderedEquals(['normal','verified','consensus']));
        for (final group in await current.getGroups()) {
          expect((await current.getGroupMembers(groupId:group.groupId)).single.keyId,'other');
          expect((await current.getGroupEvents(groupId:group.groupId)).single.eventId,'evt-${group.policy}');
        }
        if (pass==1) {
          expect(await current.markIncomingMessagesRead(peerKeyId:'other'),1);
          await current.addMessage(AndroidMessageRecord(
            envelopeId:'next',conversationId:'other',direction:'incoming',
            peerKeyId:'other',peerDisplayName:'Peer',createdAtUnixMs:now+3,
            messageCounter:3,text:'新未读',opaqueEnvelopeBase64:'AQIF',isRead:false,
          ),recipientIdentityKeyId:'self');
        }
        if(pass==2) expect(messages.singleWhere((m)=>m.text=='新未读').isRead,false);
        await current.close();
      }
    } finally {
      await first.close();
      await current.close();
      await dir.delete(recursive:true);
    }
  });
}
