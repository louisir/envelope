import 'dart:async';
import 'dart:convert';
import 'dart:math';
import 'package:crypto/crypto.dart' as crypto;
import 'package:flutter/foundation.dart';
import 'package:path/path.dart';
import 'package:sqflite_sqlcipher/sqflite.dart';
import 'android_chat_store.dart';
import 'android_group_delivery.dart';
import 'android_mailbox_reliability.dart';
import 'android_relay_ha_store.dart';
import 'android_multi_device.dart';

class AndroidDbStore {
  AndroidDbStore._()
    : _databaseFactoryOverride = null,
      _databaseDirectory = null;

  @visibleForTesting
  factory AndroidDbStore.forTesting({
    required DatabaseFactory databaseFactory,
    required String databaseDirectory,
  }) => AndroidDbStore._withDatabase(databaseFactory, databaseDirectory);

  AndroidDbStore._withDatabase(
    this._databaseFactoryOverride,
    this._databaseDirectory,
  );

  final DatabaseFactory? _databaseFactoryOverride;
  final String? _databaseDirectory;

  static final AndroidDbStore instance = AndroidDbStore._();

  Database? _db;
  Future<void>? _initializing;
  Future<Database>? _opening;

  bool get isOpen => _db != null;

  AndroidRelayHaStore get relayHa => AndroidRelayHaStore(_getDb());

  // Partial data stays in SQLCipher. A part is acknowledged only after it
  // and the replay keys commit. Never publish an unverified intermediate file.
  Future<Uint8List?> _collectDeviceFile(DatabaseExecutor txn,Map<String,Object?> event,String sender) async {
    final p=multiDeviceMap(event['payload']);
    final transfer=p['transfer'] as String;
    final size=p['size'] as int;
    final i=p['index'] as int;
    const unit=512*1024;
    final count=max(1,(size+unit-1)~/unit);
    final key='device-file:${event['sender_account_id']}:$transfer:';
    final data=base64.decode(p['data'] as String);
    if(!RegExp(r'^[0-9a-f]{32}$').hasMatch(transfer)||size<0||size>64*1024*1024||
        i<0||i>=count||event['logical_message_id']!=(i==0?transfer:'$transfer-$i')||
        data.length!=min(unit,size-i*unit)||crypto.sha256.convert(data).toString()!=p['part_hash']){
      throw const FormatException('Invalid file part');
    }
    final header=jsonEncode([sender,event['recipient_account_id'],p['name'],p['mime'],size,p['sha256']]);
    final keys={for(var j=0;j<count;j++)'$key$j','$key-header'};
    // A 64 MiB file has 128 parts. Returning every prior base64 payload
    // through the Android platform channel on each insert exhausts the
    // Java heap. Inspect keys only until the complete set is present.
    final existing = await txn.query(
      'metadata',
      columns: ['key'],
      where: _metadataKeysWhere(keys.length),
      whereArgs: keys.toList(),
    );
    if (existing.any((row) => row['key'] == '$key$i') ||
        (existing.isNotEmpty &&
            (await _readMetadata(txn, {'$key-header'}))['$key-header'] != header)) {
      throw const FormatException('Inconsistent file parts');
    }
    if(count>1 && existing.length!=count){
      final used=Sqflite.firstIntValue(await txn.rawQuery("SELECT coalesce(sum(length(value)),0) FROM metadata WHERE key LIKE 'device-file:%'"))!;
      final added = (p['data'] as String).length +
          (existing.isEmpty ? header.runes.length : 0);
      if (used + added > 128 * 1024 * 1024) {
        throw const FormatException('Partial file storage full');
      }
      await _writeMetadata(txn,'$key-header',header);
      await _writeMetadata(txn,'$key$i',p['data'] as String);
      return null;
    }
    final all = Uint8List(size);
    for (var j = 0; j < count; j++) {
      final part = j == i
          ? data
          : base64.decode((await _readMetadata(txn, {'$key$j'}))['$key$j']!);
      final offset = j * unit;
      if (part.length != min(unit, size - offset)) {
        throw const FormatException('Invalid stored part length');
      }
      all.setRange(offset, offset + part.length, part);
    }
    if (crypto.sha256.convert(all).toString() != p['sha256']) {
      throw const FormatException('Invalid file digest');
    }
    await txn.delete('metadata',where:_metadataKeysWhere(keys.length),whereArgs:keys.toList());
    return all;
  }

  // Persist the replayed controls, materialized UI rows and the device proof
  // inside one SQLite transaction. Local trust is never imported from the wire.
  Future<List<dynamic>> deviceGroupLog(String id) async {
    final data=await _readMetadata(_getDb(),{'device-group:$id'});
    return jsonDecode(data['device-group:$id']??'[]') as List;
  }

  Future<bool> hasDeviceEvent(String id) async =>
    (await _readMetadata(_getDb(),{'multi-device-event:$id'})).isNotEmpty;

  Future<void> _commitDeviceGroup(DatabaseExecutor txn,Map<String,Object?> step,{bool merge=false}) async {
    final s=multiDeviceMap(step['state']);
    final id=s['group'] as String;
    final key='device-group:$id';
    final log=step['log'] as List;
    final previous=jsonDecode((await _readMetadata(txn,{key}))[key]??'[]') as List;
    if(!merge && previous.length!=step['base'])throw StateError('群状态已更新，请重试。');
    for(var i=0;i<min(previous.length,log.length);i++){
      if(multiDeviceCanonical(previous[i])!=multiDeviceCanonical(log[i]))throw const FormatException('群历史冲突。');
    }
    if(previous.length>=log.length)return;
    final self=multiDeviceMap(step['self']);
    final group=AndroidGroupRecord(groupId:id,name:s['name'] as String,ownerKeyId:s['owner'] as String,
      policy:s['policy'] as String,epoch:s['epoch'] as int,createdAtUnixMs:s['created'] as int,
      updatedAtUnixMs:s['updated'] as int,avatarSeed:s['avatar'] as String,isActive:s['active'] as bool);
    final old={for(final row in await txn.query('group_members',where:'group_id = ?',whereArgs:[id]))
      row['key_id']:AndroidGroupMemberRecord.fromJson(row)};
    await txn.insert('groups',group.toJson(),conflictAlgorithm:ConflictAlgorithm.replace);
    for(final entry in multiDeviceMap(s['members']).entries){
      final k=entry.key;
      final prior=old[k];
      final me=k==self['key_id'];
      final row=(await txn.query('contacts',where:'key_id = ?',whereArgs:[k])).firstOrNull;
      final peer=row==null?null:AndroidContactRecord.fromJson(row);
      final active=entry.value=='active';
      final member=AndroidGroupMemberRecord(groupId:id,keyId:k,
        displayName:me?self['display_name'] as String:peer?.displayLabel??prior?.displayName??k,
        contactJson:me?jsonEncode(self):peer?.contactJson??prior?.contactJson??'',
        role:k==group.ownerKeyId?'owner':'member',status:entry.value as String,
        trustState:me?'verified':group.policy=='consensus'?(active?'consensus_admitted':'consensus_pending'):
          prior?.trustState??'unverified',invitedByKeyId:k==group.ownerKeyId?null:group.ownerKeyId,
        updatedAtUnixMs:group.updatedAtUnixMs,joinedAtUnixMs:active?(prior?.joinedAtUnixMs??group.updatedAtUnixMs):null);
      await txn.insert('group_members',member.toJson(),conflictAlgorithm:ConflictAlgorithm.replace);
    }
    for(final item in log.skip(previous.length).map(multiDeviceMap)){
      final record=AndroidGroupEventRecord(eventId:item['id'] as String,groupId:id,epoch:(item['epoch'] as int)+1,
        actorKeyId:item['actor'] as String,type:'account_group_v1',createdAtUnixMs:item['time'] as int,payloadJson:jsonEncode(item));
      await txn.insert('group_events',record.toJson());
    }
    await _writeMetadata(txn,key,jsonEncode(log));
  }

  Future<({List<AndroidContactRecord> contacts,List<AndroidMessageRecord> messages,Map<String,String> events,List<List<dynamic>> groups})> deviceHistory() =>
    _getDb().transaction((txn)async{
      if((await txn.query('metadata',where:"key LIKE 'device-file:%'",columns:['key'],limit:1)).isNotEmpty){
        throw StateError('存在未收齐的文件，请补收后再归档。');
      }
      const prefix='multi-device-event:';
      final groups=<List<dynamic>>[];
      for(final row in await txn.query('groups',columns:['group_id'])){
        final key='device-group:${row['group_id']}';
        groups.add(jsonDecode((await _readMetadata(txn,{key}))[key]!) as List);
      }
      return (groups:groups,contacts:(await txn.query('contacts')).map(AndroidContactRecord.fromJson).toList(),
        messages:(await txn.query('messages')).map(AndroidMessageRecord.fromJson).toList(),
        events:{for(final e in await txn.query('metadata',where:"key LIKE 'multi-device-event:%'"))
          (e['key'] as String).substring(prefix.length):e['value'] as String});
    });

  Future<void> mergeDeviceHistory(List<AndroidContactRecord> contacts,Map<String,String> events,
      List<Map<String,Object?>> rows,Future<AndroidMessageRecord> Function(Map<String,Object?>) materialize,
      {List<Map<String,Object?>> groups=const []}) =>
    _getDb().transaction((txn)async{
      for(final c in contacts){
        final stamp='multi-device-contact:${c.keyId}';
        if((await _readMetadata(txn,{stamp})).isEmpty){
          await txn.insert('contacts',c.toJson(),conflictAlgorithm:ConflictAlgorithm.ignore);
        }
      }
      for(final g in groups){await _commitDeviceGroup(txn,g,merge:true);}
      final ids=<String>{};
      for(final row in rows){
        if(row['group']!=null && (await txn.query('group_members',columns:['key_id'],where:'group_id = ? AND key_id = ?',whereArgs:[row['group'],row['peer']])).isEmpty)throw const FormatException('Unknown historical member');
        final id=row['id'] as String;
        if(!ids.add(id)||!events.containsKey(id))throw const FormatException('Invalid history id');
        if((await _readMetadata(txn,{'multi-device-event:$id'})).isNotEmpty)continue;
        final message=await materialize(row);
        await txn.insert('messages',message.toJson());
      }
      for(final item in events.entries){
        final key='multi-device-event:${item.key}';
        final old=(await _readMetadata(txn,{key}))[key];
        if(!RegExp(r'^[a-f0-9]{64}$').hasMatch(item.value)||(old!=null&&old!=item.value)){
          throw const FormatException('Conflicting history proof');
        }
        if(old==null)await _writeMetadata(txn,key,item.value);
      }
    });

  Future<void> addDeviceSeal(AndroidMessageRecord message,String hash,String counterKey,String eid) =>
    _getDb().transaction((txn)async{
      final key='multi-device-event:${message.envelopeId}';
      if((await _readMetadata(txn,{key,counterKey})).isNotEmpty)throw const FormatException('离线信封已拆封。');
      await txn.insert('messages',message.toJson());
      await _writeMetadata(txn,key,hash);
      await _writeMetadata(txn,counterKey,eid);
    });

  Future<void> stageMultiDeviceOutgoing({
    Map<String,Object?>? groupStep,
    List<Map<String,Object?>>? fileEvents,
    required AndroidMessageRecord? message,
    required Map<String, Object?> event,
    required List<RelayOutgoingEnvelope> envelopes,
    Map<String, ({String account, String contact, String binding})>? recipients,
    String? contactSyncStamp,
  }) async {
    await relayHa.stageOutgoing(
      envelopes,
      persistBusiness: (txn) async {
        // Commit the proof keys and device-to-account links with the complete
        // fanout. This avoids two extra SQLCipher commits per recipient.
        final isGroup = event['event_kind'] == 'account_group_v1';
        if (isGroup != (groupStep != null)) {
          throw StateError('Missing or unexpected group authorization');
        }
        final authorizedAccounts = <String>{
          event['sender_account_id'] as String,
          if (groupStep != null)
            ...(groupStep['targets'] as List).cast<String>()
          else
            event['recipient_account_id'] as String,
        };
        if (groupStep != null) {
          final targets = (groupStep['targets'] as List).cast<String>();
          final owners = recipients?.values.map((v) => v.account).toSet();
          if (owners == null || !owners.containsAll(targets) || targets.isEmpty ||
              event['sender_account_id'] != event['recipient_account_id'] ||
              event['sender_account_id'] != multiDeviceMap(groupStep['self'])['key_id']) {
            throw StateError('Incomplete group fanout');
          }
        }
        if (recipients != null) {
          final ids = envelopes.map((e) => e.recipientKeyId).toSet();
          if (ids.length * (fileEvents?.length ?? 1) != envelopes.length || recipients.length != ids.length ||
              (fileEvents!=null && ids.any((id)=>envelopes.where((e)=>e.recipientKeyId==id).length!=fileEvents.length))) {
            throw StateError('Unexpected device fanout');
          }
          final previous = await _readMetadata(txn, {
            for (final id in ids) ...[
              'relay_ha_contact:$id',
              'multi-device-recipient:$id',
              'multi-device-binding:$id',
            ],
          });
          final bound=<String>{};
          for (final envelope in envelopes) {
            final id = envelope.recipientKeyId;
            if(!bound.add(id))continue;
            final owner = recipients[id];
            if (owner == null || owner.account.isEmpty || owner.binding.isEmpty ||
                !authorizedAccounts.contains(owner.account) ||
                multiDeviceMap(jsonDecode(owner.contact))['key_id'] != id) {
              throw StateError('Missing authorized recipient metadata');
            }
            final pin = jsonDecode(owner.binding);
            if (pin is! List || pin.length != 4 || pin[0] != owner.account ||
                pin[1] != id || pin[2] is! String || pin[2] == '' ||
                pin[3] is! int || (pin[3] as int) < 1) {
              throw StateError('Invalid device recipient binding');
            }
            final proof = previous['relay_ha_contact:$id'];
            final root = previous['multi-device-recipient:$id'];
            final binding = previous['multi-device-binding:$id'];
            if ((root != null && root != owner.account) ||
                (binding != null && binding != owner.binding) ||
                (proof != null && proof != owner.contact &&
                    multiDeviceCanonical(jsonDecode(proof)) !=
                        multiDeviceCanonical(jsonDecode(owner.contact)))) {
              throw StateError('Conflicting device proof or owner');
            }
            if (proof == null) {
              await _writeMetadata(txn, 'relay_ha_contact:$id', owner.contact);
            }
            if (root == null) {
              await _writeMetadata(txn, 'multi-device-recipient:$id', owner.account);
            }
            if (binding == null) {
              await _writeMetadata(txn, 'multi-device-binding:$id', owner.binding);
            }
          }
        }
        if(groupStep!=null)await _commitDeviceGroup(txn,groupStep);
        for(final value in fileEvents ?? [event]){
          if(!await _rememberMultiDeviceEvent(txn,value) && fileEvents!=null)throw StateError('Duplicate outgoing file event');
        }
        if (event['event_kind'] == 'read_sync') {
          await _finishReadSync(txn, multiDeviceReadIds(
            event, event['sender_account_id'] as String,
          ));
        }
        if (contactSyncStamp != null && event['event_kind'] == 'contact_sync') {
          await _finishContactSync(txn, contactSyncStamp);
        }
        if (message != null) {
          await txn.insert(
            'messages',
            message.toJson(),
            conflictAlgorithm: ConflictAlgorithm.ignore,
          );
        }
      },
    );
  }

  Future<({String account, String contact, String? binding})?> multiDeviceRecipient(
    String deviceKeyId,
  ) async {
    final keys = await _readMetadata(_getDb(), {
      'multi-device-recipient:$deviceKeyId',
      'multi-device-binding:$deviceKeyId',
      'relay_ha_contact:$deviceKeyId',
    });
    final account = keys['multi-device-recipient:$deviceKeyId'];
    final contact = keys['relay_ha_contact:$deviceKeyId'];
    return account == null || contact == null
        ? null
        : (
            account: account,
            contact: contact,
            binding: keys['multi-device-binding:$deviceKeyId'],
          );
  }

  @visibleForTesting
  Future<void> rememberMultiDeviceRecipientAccount(
    String deviceKeyId,
    String accountKeyId,
  ) => _getDb().transaction((txn) async {
    final key = 'multi-device-recipient:$deviceKeyId';
    final prior = (await _readMetadata(txn, {key}))[key];
    if (prior != null && prior != accountKeyId) {
      throw StateError('Conflicting device owner');
    }
    await _writeMetadata(txn, key, accountKeyId);
  });

  static String _eventKey(Map<String, Object?> event) =>
      'multi-device-event:${event['sender_account_id']}:${event['logical_message_id']}';

  Future<bool> _rememberMultiDeviceEvent(
    DatabaseExecutor txn,
    Map<String, Object?> event, {
    Map<String, String>? metadata,
    Batch? batch,
  }) async {
    final key = _eventKey(event);
    final hash = crypto.sha256
        .convert(utf8.encode(multiDeviceCanonical(event)))
        .toString();
    final old = metadata ?? await _readMetadata(txn, {key});
    if (old[key] != null) {
      if (old[key] != hash) {
        throw const AndroidMultiDeviceRejected(
          'logical_id_conflict',
          'Conflicting authenticated logical message',
        );
      }
      return false;
    }
    await _writeMetadata(txn, key, hash, batch: batch);
    return true;
  }

  /// Device transport replay, logical deduplication, business effects and the
  /// HA delivery descriptor commit together before any delivery signature.
  Future<bool> commitMultiDeviceIncoming({
    Map<String,Object?>? groupStep,
    Future<AndroidMessageRecord> Function()? saveGroupMessage,
    Future<AndroidMessageRecord> Function(Uint8List)? saveFile,
    required Map<String, Object?> opened,
    required String envelopeBase64,
    AndroidMessageRecord? message,
    List<Map<String, Object?>> contacts = const [],
    bool recordRelayReceipt = true,
    AndroidContactRecord? provisionalContact,
    AndroidContactRecord? authorizedContact,
    void Function(String phase)? onPhase,
  }) async {
    final event = multiDeviceMap(opened['event']);
    final sender = opened['sender_key_id'] as String;
    final id = opened['envelope_id'] as String;
    final inboxKey = _inboxKey(sender, id);
    final counterKey =
        'multi-device-counter:${opened['recipient_key_id']}:$sender:${opened['message_counter']}';
    if (recordRelayReceipt && envelopeBase64.isEmpty) {
      throw const FormatException('Missing multi-device ciphertext');
    }
    return _getDb().transaction((txn) async {
      onPhase?.call('sql_tx_begin_ms');
      // These independent keys share one SQLCipher transaction snapshot.
      // Keep the receive deadline check after the business writes.
      final keys = {
        counterKey,
        _eventKey(event),
        if (message?.direction == 'incoming') '$_earlyRead${message!.envelopeId}',
        if (recordRelayReceipt) inboxKey,
        if (recordRelayReceipt) 'multi-device-inbox:$id',
      };
      final ordinaryChat =
          recordRelayReceipt &&
          (event['event_kind'] == 'chat_text' || event['event_kind']=='chat_file') &&
          provisionalContact == null &&
          contacts.isEmpty;
      RelayPriorOutcome? priorOutcome;
      var storedMessage = message;
      late final Map<String, String> prior;
      if (message != null && ordinaryChat) {
        final args = keys.toList();
        final snapshot = await AndroidRelayHaStore.readIncomingChecks(
          txn,
          senderKeyId: sender,
          recipientKeyId: opened['recipient_key_id'] as String,
          envelopeId: id,
          addChecks: (batch) {
            batch.query(
              'metadata',
              columns: ['key', 'value'],
              where: _metadataKeysWhere(args.length),
              whereArgs: args,
            );
            if (authorizedContact != null) {
              batch.query(
                'contacts',
                columns: ['key_id', 'display_name', 'contact_json', 'remark'],
                where: 'key_id = ?',
                whereArgs: [authorizedContact.keyId],
                limit: 1,
              );
            }
          },
        );
        prior = _metadataValues(snapshot.checks.first);
        priorOutcome = snapshot.outcome;
        if (authorizedContact != null) {
          // Authorization still used the local contact before open(). Never
          // trust a stale key if the contact changed during verification.
          final rows = snapshot.checks[1];
          if (rows.isEmpty) {
            throw const FormatException('Message account is not a known contact');
          }
          final current = AndroidContactRecord.fromJson(rows.single);
          if (current.keyId != event['sender_account_id'] ||
              current.keyId != message.peerKeyId ||
              current.contactJson != authorizedContact.contactJson) {
            throw StateError('Contact changed during envelope verification');
          }
          if (current.displayLabel != message.peerDisplayName) {
            storedMessage = message.copyWith(peerDisplayName: current.displayLabel);
          }
        }
      } else {
        if (authorizedContact != null) {
          throw StateError('Unexpected inbox contact binding');
        }
        prior = await _readMetadata(txn, keys);
      }
      onPhase?.call('sql_reads_ready_ms');
      if (prior[counterKey] != null &&
          prior[counterKey] != opened['envelope_id']) {
        throw const AndroidMultiDeviceRejected(
          'counter_replay',
          'Device message counter replay',
        );
      }
      // Batch platform calls within this one envelope's transaction. Never
      // acknowledge or advance a counter on a partially successful batch.
      final business = txn.batch();
      final fresh = await _rememberMultiDeviceEvent(
        txn,
        event,
        metadata: prior,
        batch: business,
      );
      if (fresh) {
        if(event['event_kind']=='account_group_v1'){
          if(groupStep==null)throw const FormatException('Missing group checks');
          await _commitDeviceGroup(txn,groupStep);
          if(saveGroupMessage!=null)storedMessage=await saveGroupMessage();
        }
        if(event['event_kind']=='chat_file') {
          if(saveFile==null)throw const FormatException('Missing file sink');
          final bytes=await _collectDeviceFile(txn,event,sender);
          storedMessage=bytes==null ? null : await saveFile(bytes);
        }
        if (event['event_kind'] == 'read_sync') {
          final ids = multiDeviceReadIds(event, event['recipient_account_id'] as String);
          final existing = await _readMetadata(txn, {
            for (final id in ids) 'multi-device-event:$id',
          });
          for (final id in ids) {
            if (existing.containsKey('multi-device-event:$id') && (await txn.query('messages',columns:['envelope_id'],where:'envelope_id = ?',whereArgs:[id])).isNotEmpty) {
              business.update('messages', {'is_read': 1},
                  where: 'envelope_id = ? AND direction = ?',
                  whereArgs: [id, 'incoming']);
            } else {
              business.insert('metadata', {'key': '$_earlyRead$id', 'value': '1'},
                  conflictAlgorithm: ConflictAlgorithm.ignore);
            }
          }
        }
        if (storedMessage != null) {
          final earlyKey = '$_earlyRead${storedMessage.envelopeId}';
          if (storedMessage.direction == 'incoming' && prior[earlyKey] == '1') {
            storedMessage = storedMessage.copyWith(isRead: true);
            business.delete('metadata', where: 'key = ?', whereArgs: [earlyKey]);
          }
          business.insert(
            'messages',
            storedMessage.toJson(),
            conflictAlgorithm: saveFile==null ? ConflictAlgorithm.ignore : ConflictAlgorithm.abort,
          );
        }
        // A mirror can supply a display contact but has no authoritative
        // revision. Never let it override a tombstone or mint a competing edit.
        if (provisionalContact != null) {
          final id = provisionalContact.keyId;
          final key = 'multi-device-contact-payload:$id';
          final old = await _readMetadata(txn, {key});
          if (old[key] == null &&
              (await txn.query(
                'contacts',
                columns: ['key_id'],
                where: 'key_id = ?',
                whereArgs: [id],
              )).isEmpty) {
            await txn.insert('contacts', provisionalContact.toJson());
            await _writeMetadata(
              txn,
              'multi-device-contact-provisional:$id',
              '1',
            );
          }
        }
        for (final rawItem in contacts) {
          if (event['event_kind'] == 'contact_sync' &&
              multiDeviceMap(rawItem['contact'])['key_id'] ==
                  event['recipient_account_id']) {
            continue;
          }
          final item = normalizeMultiDeviceContact(rawItem);
          final contact = multiDeviceMap(item['contact']);
          final id = contact['key_id'] as String;
          final stampKey = 'multi-device-contact:$id';
          final stamp = multiDeviceContactStamp(item);
          final payloadKey = 'multi-device-contact-payload:$id';
          final old = await _readMetadata(txn, {
            stampKey,
            payloadKey,
            'multi-device-logical-clock',
          });
          final record = AndroidContactRecord(
            keyId: id,
            displayName: contact['display_name'] as String,
            contactJson: jsonEncode(contact),
            remark: item['remark'] as String?,
          );
          final provisionalKey = 'multi-device-contact-provisional:$id';
          final observed = max(
            int.tryParse(old['multi-device-logical-clock'] ?? '') ?? 0,
            (item['revision'] as num).toInt(),
          );
          await _writeMetadata(
            txn,
            'multi-device-logical-clock',
            observed.toString(),
          );
          if (old[stampKey] == stamp &&
              old[payloadKey] != null &&
              multiDeviceCanonical(jsonDecode(old[payloadKey]!)) !=
                  multiDeviceCanonical(item)) {
            throw const AndroidMultiDeviceRejected(
              'contact_revision_conflict',
              'Conflicting contact at the same logical revision',
            );
          }
          if (old[stampKey] != null && old[stampKey]!.compareTo(stamp) >= 0) {
            continue;
          }
          await txn.delete(
            'metadata',
            where: 'key = ?',
            whereArgs: [provisionalKey],
          );
          if (item['deleted'] == true) {
            await txn.delete('contacts', where: 'key_id = ?', whereArgs: [id]);
          } else {
            await txn.insert(
              'contacts',
              record.toJson(),
              conflictAlgorithm: ConflictAlgorithm.replace,
            );
          }
          await _writeMetadata(txn, stampKey, stamp);
          await _writeMetadata(
            txn,
            'multi-device-contact-payload:$id',
            jsonEncode(item),
          );
        }
      }
      if (prior[counterKey] == null) {
        await _writeMetadata(txn, counterKey, id, batch: business);
      }
      final raw = recordRelayReceipt ? prior[inboxKey] : null;
      final deadline = raw == null
          ? null
          : multiDeviceMap(jsonDecode(raw))['not_after'] as int?;
      // Only the unambiguous first delivery of a normal, bounded chat uses
      // a single ordered write batch. Keep the old path for every replay,
      // earlier outcome, provisional contact, sync, offline and legacy row.
      final combineWrites =
          ordinaryChat &&
          event['event_kind'] == 'chat_text' &&
          fresh &&
          prior[counterKey] == null &&
          priorOutcome?.isNew == true &&
          prior['multi-device-inbox:$id'] == null &&
          deadline != null;
      if (!combineWrites && (fresh || prior[counterKey] == null)) {
        await business.commit(noResult: true);
      }
      if (!combineWrites) onPhase?.call('sql_business_ready_ms');
      if (recordRelayReceipt) {
        final receivedAt = DateTime.now().millisecondsSinceEpoch;
        _checkDeliveryDeadline(receivedAt, deadline);
        final delivery = combineWrites ? business : txn.batch();
        if (event['event_kind'] == 'chat_file') {
          // A part and its replay marker have committed to this transaction.
          // Only the verified, persisted file can promote earlier receipts.
          final transfer = multiDeviceMap(event['payload'])['transfer'] as String;
          await AndroidRelayHaStore.recordDeviceFilePart(
            txn,
            senderKeyId: sender,
            recipientKeyId: opened['recipient_key_id'] as String,
            envelopeId: id,
            envelopeBase64: envelopeBase64,
            transferId: 'device-file:${event['sender_account_id']}:$transfer',
            receivedAt: receivedAt,
            complete: fresh && storedMessage != null,
          );
        } else {
          await AndroidRelayHaStore.recordOutcomeInTransaction(
            txn,
            batch: delivery,
            priorOutcome: priorOutcome,
            stampAfterBusinessWrites: combineWrites,
            senderKeyId: sender,
            recipientKeyId: opened['recipient_key_id'] as String,
            envelopeId: id,
            envelopeBase64: envelopeBase64,
            receivedAt: receivedAt,
            onPreviouslyRejected: () => throw const AndroidMultiDeviceRejected(
              'previously_rejected',
              'Envelope was already rejected by this device',
            ),
          );
        }
        await _removeMultiDeviceInboxItem(
          txn,
          opened,
          metadata: prior,
          batch: delivery,
        );
        if (combineWrites) {
          onPhase?.call('sql_combined_begin_ms');
          final writtenAt = await AndroidRelayHaStore.flushChatDelivery(
            delivery,
            senderKeyId: sender,
            recipientKeyId: opened['recipient_key_id'] as String,
            envelopeId: id,
          );
          onPhase?.call('sql_delivery_ready_ms');
          final finishedAt = DateTime.now().millisecondsSinceEpoch;
          _checkDeliveryDeadline(writtenAt, deadline);
          _checkDeliveryDeadline(finishedAt, deadline);
          if (writtenAt < receivedAt || finishedAt < writtenAt) {
            throw StateError('Database receipt clock moved backwards');
          }
        } else {
          await delivery.commit(noResult: true);
          onPhase?.call('sql_delivery_ready_ms');
        }
      }
      return fresh;
    });
  }

  static void _checkDeliveryDeadline(int timestamp, int? deadline) {
    if (deadline != null && timestamp >= deadline) {
      throw const AndroidMultiDeviceRejected(
        'expired',
        'Mailbox envelope expired before durable acceptance',
      );
    }
  }

  static String _inboxKey(String sender, String id) =>
      'multi-device-inbox:${jsonEncode([sender, id])}';

  Future<void> _removeMultiDeviceInboxItem(
    DatabaseExecutor txn,
    Map<String, Object?> envelope, {
    Map<String, String>? metadata,
    Batch? batch,
  }) async {
    final sender = envelope['sender_key_id'] as String;
    final id = envelope['envelope_id'] as String;
    final target = batch ?? txn.batch();
    target.delete(
      'metadata',
      where: 'key = ?',
      whereArgs: [_inboxKey(sender, id)],
    );
    // Existing in-flight rows predate the composite mailbox key.
    final oldKey = 'multi-device-inbox:$id';
    final old = (metadata ?? await _readMetadata(txn, {oldKey}))[oldKey];
    if (old != null &&
        multiDeviceMap(jsonDecode(old))['sender_key_id'] == sender) {
      target.delete('metadata', where: 'key = ?', whereArgs: [oldKey]);
    }
    if (batch == null) await target.commit(noResult: true);
  }

  Future<void> queueMultiDeviceIncoming({
    required String envelopeId,
    required String senderKeyId,
    required String envelopeBase64,
    int? notAfter,
    Batch? batch,
  }) async {
    final target = batch ?? _getDb().batch();
    target.insert('metadata', {
      'key': _inboxKey(senderKeyId, envelopeId),
      'value': jsonEncode({
        'envelope_id': envelopeId,
        'sender_key_id': senderKeyId,
        'envelope_b64': envelopeBase64,
        'not_after': ?notAfter,
      }),
    }, conflictAlgorithm: ConflictAlgorithm.replace);
    if (batch == null) await target.commit(noResult: true);
  }

  Future<void> rejectMultiDeviceIncoming(
    Map<String, Object?> envelope,
    String recipientKeyId,
    AndroidMultiDeviceRejected error,
  ) async {
    final body = envelope['envelope_b64'] as String;
    final bytes = base64Url.decode(base64Url.normalize(body));
    final now = DateTime.now().millisecondsSinceEpoch;
    await _getDb().transaction((txn) async {
      await txn.insert(
        'mailbox_quarantine',
        AndroidMailboxQuarantineRecord(
          envelopeId: envelope['envelope_id'] as String,
          senderKeyId: envelope['sender_key_id'] as String,
          reasonCode: error.reasonCode,
          reasonDetail: sanitizeAndroidMailboxFailureDetail(error.message),
          envelopeSha256: crypto.sha256.convert(bytes).toString(),
          envelopeSizeBytes: bytes.length,
          quarantinedAtUnixMs: now,
        ).toJson(),
        conflictAlgorithm: ConflictAlgorithm.ignore,
      );
      final deadline = envelope['not_after'] as int?;
      if (deadline == null || now < deadline) {
        await AndroidRelayHaStore.recordOutcomeInTransaction(
          txn,
          senderKeyId: envelope['sender_key_id'] as String,
          recipientKeyId: recipientKeyId,
          envelopeId: envelope['envelope_id'] as String,
          envelopeBase64: body,
          receivedAt: now,
          outcome: 'rejected',
          reasonCode: error.reasonCode.toUpperCase(),
        );
      }
      await txn.rawDelete(
        '''
        DELETE FROM mailbox_quarantine WHERE rowid IN (
          SELECT rowid FROM mailbox_quarantine
          ORDER BY quarantined_at_unix_ms DESC, rowid DESC LIMIT -1 OFFSET ?
        )
      ''',
        [androidMaximumMailboxQuarantineRecords],
      );
      await _removeMultiDeviceInboxItem(txn, envelope);
    });
  }

  // Keep the expression and predicate identical to the partial index. NOCASE
  // includes every ASCII prefix matched by SQLite's default LIKE. The original
  // LIKE still decides membership, including on case-sensitive connections.
  static const _inboxPrefix = 'multi-device-inbox:';
  static const _inboxPrefixExpression = 'substr(key,1,19) COLLATE NOCASE';
  static const _inboxPrefixCondition =
      "$_inboxPrefixExpression = '$_inboxPrefix'";

  // Snapshot the order once. Bound each native result by encoded size
  // rather than returning an entire file's ciphertext in a channel reply.
  Future<List<Map<String, Object?>>> pendingMultiDeviceIncoming() =>
      _getDb().transaction((txn) async {
        final index = await txn.rawQuery(
          'SELECT key, length(CAST(value AS BLOB)) AS bytes FROM metadata '
          'WHERE key LIKE ? AND $_inboxPrefixCondition ORDER BY rowid ASC',
          ['$_inboxPrefix%'],
        );
        final pending = <Map<String, Object?>>[];
        for (var start = 0; start < index.length;) {
          final keys = <String>{};
          var bytes = 0;
          while (start < index.length && keys.length < 256) {
            final row = index[start];
            final next = row['bytes'] as int;
            if (keys.isNotEmpty && bytes + next > 2 * 1024 * 1024) break;
            keys.add(row['key'] as String);
            bytes += next;
            start++;
          }
          final page = await _readMetadata(txn, keys);
          for (final key in keys) {
            pending.add(multiDeviceMap(jsonDecode(page[key]!)));
          }
        }
        return pending;
      }, exclusive: false);

  Future<Map<String, int>> processMultiDeviceInbox({
    required String recipientKeyId,
    required Future<bool> Function(
      Map<String, Object?> envelope,
      Map<String, Object?>? next,
    ) importEnvelope,
    void Function(Map<String, Object?>, Object, bool)? report,
  }) async {
    var imported = 0;
    var duplicates = 0;
    var quarantined = 0;
    var deferred = 0;
    final pending = await pendingMultiDeviceIncoming();
    for (final (index, envelope) in pending.indexed) {
      try {
        final deadline = envelope['not_after'] as int?;
        if (deadline != null &&
            DateTime.now().millisecondsSinceEpoch >= deadline) {
          throw const AndroidMultiDeviceRejected(
            'expired',
            'Mailbox envelope expired before processing',
          );
        }
        final next = index + 1 < pending.length ? pending[index + 1] : null;
        if (await importEnvelope(envelope, next)) {
          imported++;
        } else {
          duplicates++;
        }
      } on AndroidMultiDeviceRejected catch (error) {
        try {
          await rejectMultiDeviceIncoming(envelope, recipientKeyId, error);
          quarantined++;
          report?.call(envelope, error, true);
        } catch (persistenceError) {
          deferred++;
          report?.call(envelope, persistenceError, false);
        }
      } catch (error) {
        deferred++;
        report?.call(envelope, error, false);
      }
    }
    return {
      'imported': imported,
      'duplicates': duplicates,
      'quarantined': quarantined,
      'deferred_remaining': deferred,
    };
  }

  Future<void> _touchMultiDeviceContactInExecutor(
    DatabaseExecutor txn,
    String keyId,
    String authorDeviceId,
  ) async {
    final rows = await txn.query(
      'contacts',
      where: 'key_id = ?',
      whereArgs: [keyId],
      limit: 1,
    );
    if (rows.isEmpty) return;
    final contact = AndroidContactRecord.fromJson(rows.single);
    final key = 'multi-device-contact-payload:$keyId';
    final old = await _readMetadata(txn, {key, 'multi-device-logical-clock'});
    final previous = old[key] == null
        ? 0
        : (multiDeviceMap(jsonDecode(old[key]!))['revision'] as num).toInt();
    final revision =
        max(
          previous,
          int.tryParse(old['multi-device-logical-clock'] ?? '') ?? 0,
        ) +
        1;
    final item = {
      'contact': jsonDecode(contact.contactJson),
      'remark': contact.remark,
      'revision': revision,
      'author_device_id': authorDeviceId,
      'deleted': false,
    };
    final stamp = multiDeviceContactStamp(item);
    await txn.delete(
      'metadata',
      where: 'key = ?',
      whereArgs: ['multi-device-contact-provisional:$keyId'],
    );
    await _writeMetadata(txn, key, jsonEncode(item));
    await _writeMetadata(txn, 'multi-device-contact:$keyId', stamp);
    await _writeMetadata(txn, _pendingContactSync, stamp);
    await _writeMetadata(
      txn,
      'multi-device-logical-clock',
      revision.toString(),
    );
  }

  Future<void> touchMultiDeviceContact(String keyId, String authorDeviceId) =>
      _getDb().transaction(
        (txn) => _touchMultiDeviceContactInExecutor(txn, keyId, authorDeviceId),
      );

  static const _pendingContactSync = 'multi-device-contact-dirty';

  Future<String?> pendingContactSync() async => (await _readMetadata(_getDb(), {
    _pendingContactSync,
  }))[_pendingContactSync];

  // Clear the marker only when this exact revision has been queued durably
  // (or the directory confirms there are no linked devices).
  Future<void> _finishContactSync(
    DatabaseExecutor executor,
    String stamp,
  ) async {
    await executor.delete(
      'metadata',
      where: 'key = ? AND value = ?',
      whereArgs: [_pendingContactSync, stamp],
    );
  }

  Future<void> finishContactSyncWithoutPeers(String stamp) =>
      _finishContactSync(_getDb(), stamp);

  Future<void> updateMultiDeviceContactRemark(
    String keyId,
    String remark,
    String authorDeviceId,
  ) => _getDb().transaction((txn) async {
    await txn.update(
      'contacts',
      {'remark': remark.trim().isEmpty ? null : remark.trim()},
      where: 'key_id = ?',
      whereArgs: [keyId],
    );
    await _touchMultiDeviceContactInExecutor(txn, keyId, authorDeviceId);
  });

  Future<List<Map<String, Object?>>> multiDeviceContactSnapshot(
    String authorDeviceId, {
    String? localAccountId,
  }) async {
    for (final contact in await getContacts()) {
      if (contact.keyId == localAccountId) continue;
      final key = 'multi-device-contact-payload:${contact.keyId}';
      final provisional = 'multi-device-contact-provisional:${contact.keyId}';
      final old = await _readMetadata(_getDb(), {key, provisional});
      if (old[key] == null && old[provisional] == null) {
        await touchMultiDeviceContact(contact.keyId, authorDeviceId);
      }
    }
    final rows = await _getDb().query(
      'metadata',
      columns: ['value'],
      where: 'key LIKE ? AND key <> ?',
      whereArgs: [
        'multi-device-contact-payload:%',
        'multi-device-contact-payload:$localAccountId',
      ],
      orderBy: 'key ASC',
    );
    return [
      for (final row in rows)
        multiDeviceMap(jsonDecode(row['value'] as String)),
    ];
  }

  Future<bool> deleteMultiDeviceContact(String keyId, String authorDeviceId) =>
      _getDb().transaction((txn) async {
        final present = await txn.query(
          'contacts',
          columns: ['key_id'],
          where: 'key_id = ?',
          whereArgs: [keyId],
        );
        if (present.isEmpty) return false;
        await _touchMultiDeviceContactInExecutor(txn, keyId, authorDeviceId);
        final key = 'multi-device-contact-payload:$keyId';
        final stored = await _readMetadata(txn, {key});
        final item = {
          ...multiDeviceMap(jsonDecode(stored[key]!)),
          'deleted': true,
        };
        await _writeMetadata(txn, key, jsonEncode(item));
        await _writeMetadata(
          txn,
          'multi-device-contact:$keyId',
          multiDeviceContactStamp(item),
        );
        await txn.delete('contacts', where: 'key_id = ?', whereArgs: [keyId]);
        return true;
      });

  Future<bool> hasMultiDeviceContactTombstone(String keyId) async {
    final key = 'multi-device-contact-payload:$keyId';
    final stored = await _readMetadata(_getDb(), {key});
    return stored[key] != null &&
        multiDeviceMap(jsonDecode(stored[key]!))['deleted'] == true;
  }

  Future<void> init(String password) => ensureOpen(() async => password);

  // Startup identity and chat reads share the entire attempt, including the
  // Android Keystore request. Never store a password or a password future.
  Future<void> ensureOpen(Future<String> Function() readPassword) {
    if (_db != null) return Future<void>.value();
    final pending = _initializing;
    if (pending != null) return pending;

    late final Future<void> attempt;
    void checkActive() {
      if (!identical(_initializing, attempt)) {
        throw StateError('Database closed during initialization.');
      }
    }

    // Publish the attempt before invoking even a synchronous/throwing reader.
    attempt = Future<void>.microtask(() async {
      try {
        checkActive();
        final password = await readPassword();
        checkActive();
        final opening = _open(password);
        _opening = opening;
        final db = await opening;
        checkActive();
        _db = db;
      } finally {
        if (identical(_initializing, attempt)) {
          _opening = null;
          _initializing = null;
        }
      }
    });
    _initializing = attempt;
    return attempt;
  }

  Future<Database> _open(String password) async {
    final factory = _databaseFactoryOverride ?? databaseFactory;
    final dbDir = _databaseDirectory ?? await factory.getDatabasesPath();
    final dbPath = join(dbDir, 'envelope_chat_secure.db');

    return factory.openDatabase(
      dbPath,
      options: SqlCipherOpenDatabaseOptions(
        password: password,
        version: 15,
        onConfigure: (db) async {
          await db.rawQuery('PRAGMA journal_mode=WAL');
          await db.execute('PRAGMA synchronous=FULL');
          final mode = await db.rawQuery('PRAGMA synchronous');
          if (mode.single.values.single != 2) {
            throw StateError('SQLite FULL durability is required');
          }
        },
        onCreate: (db, version) async {
          await db.execute('''
          CREATE TABLE contacts (
            key_id TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            contact_json TEXT NOT NULL,
            remark TEXT,
            device_id TEXT,
            p2p_ticket TEXT,
            p2p_ticket_updated_at_unix_ms INTEGER
          )
        ''');

          await db.execute('''
          CREATE TABLE messages (
            envelope_id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            direction TEXT NOT NULL,
            peer_key_id TEXT NOT NULL,
            peer_display_name TEXT NOT NULL,
            created_at_unix_ms INTEGER NOT NULL,
            message_counter INTEGER NOT NULL,
            text TEXT NOT NULL,
            opaque_envelope_b64 TEXT NOT NULL,
            delivery_status TEXT NOT NULL,
            delivery_detail TEXT,
            delivery_updated_at_unix_ms INTEGER,
            attachment_uri TEXT,
            attachment_path TEXT,
            attachment_mime TEXT,
            attachment_deleted_at_unix_ms INTEGER,
            is_read INTEGER NOT NULL DEFAULT 1
          )
        ''');

          await db.execute('''
          CREATE TABLE metadata (
            key TEXT PRIMARY KEY,
            value TEXT
          )
        ''');
          await _createFileTransferTables(db);
          await _createSealedEnvelopeTable(db);
          await _createGroupTables(db);
          await _createReceivedMessageCounterTable(db);
          await _createPendingEnvelopeTable(db);
          await _createMailboxReliabilityTables(db);
          await AndroidRelayHaStore.createTables(db);
        },
        onUpgrade: (db, oldVersion, newVersion) async {
          if (oldVersion < 2) {
            await db.execute('ALTER TABLE contacts ADD COLUMN remark TEXT');
          }
          if (oldVersion < 3) {
            await db.execute('''
            CREATE TABLE messages_new (
              envelope_id TEXT PRIMARY KEY,
              conversation_id TEXT NOT NULL,
              direction TEXT NOT NULL,
              peer_key_id TEXT NOT NULL,
              peer_display_name TEXT NOT NULL,
              created_at_unix_ms INTEGER NOT NULL,
              message_counter INTEGER NOT NULL,
              text TEXT NOT NULL,
              opaque_envelope_b64 TEXT NOT NULL,
              delivery_status TEXT NOT NULL,
              delivery_detail TEXT,
              delivery_updated_at_unix_ms INTEGER
            )
          ''');
            await db.execute('''
            INSERT INTO messages_new (
              envelope_id,
              conversation_id,
              direction,
              peer_key_id,
              peer_display_name,
              created_at_unix_ms,
              message_counter,
              text,
              opaque_envelope_b64,
              delivery_status,
              delivery_detail,
              delivery_updated_at_unix_ms
            )
            SELECT
              envelope_id,
              conversation_id,
              direction,
              peer_key_id,
              peer_display_name,
              created_at_unix_ms,
              message_counter,
              text,
              '',
              delivery_status,
              delivery_detail,
              delivery_updated_at_unix_ms
            FROM messages
          ''');
            await db.execute('DROP TABLE messages');
            await db.execute('ALTER TABLE messages_new RENAME TO messages');
          }
          if (oldVersion < 4) {
            await _createFileTransferTables(db);
          }
          if (oldVersion < 5) {
            await db.execute(
              'ALTER TABLE messages ADD COLUMN attachment_uri TEXT',
            );
            await db.execute(
              'ALTER TABLE messages ADD COLUMN attachment_path TEXT',
            );
            await db.execute(
              'ALTER TABLE messages ADD COLUMN attachment_mime TEXT',
            );
          }
          if (oldVersion < 6) {
            await _createSealedEnvelopeTable(db);
          }
          if (oldVersion < 7) {
            await _createGroupTables(db);
          }
          if (oldVersion < 8) {
            await _addSealedEnvelopeFileColumns(db);
          }
          if (oldVersion < 9) {
            await _addCachedFileDeletedColumns(db);
          }
          if (oldVersion < 10) {
            await _createReceivedMessageCounterTable(db);
            await _backfillReceivedMessageCounters(db);
          }
          if (oldVersion < 11) {
            await _migrateReceivedMessageCountersToRecipientScope(db);
          }
          if (oldVersion < 12) {
            await _createPendingEnvelopeTable(db);
          }
          if (oldVersion < 13) {
            await _addColumnIfMissing(
              db,
              'messages',
              'is_read',
              'is_read INTEGER NOT NULL DEFAULT 1',
            );
          }
          if (oldVersion < 14) {
            await _addColumnIfMissing(
              db,
              'pending_envelopes',
              'logical_kind',
              "logical_kind TEXT NOT NULL DEFAULT 'message'",
            );
            await _createMailboxReliabilityTables(db);
          }
          if (oldVersion < 15) {
            await AndroidRelayHaStore.createTables(db);
            await db.update(
              'messages',
              {'delivery_status': AndroidDeliveryStatus.legacySent},
              where: 'direction = ? AND delivery_status = ?',
              whereArgs: ['outgoing', AndroidDeliveryStatus.sent],
            );
          }
        },
        onOpen: (db) async {
          await db.execute('''
            CREATE INDEX IF NOT EXISTS idx_metadata_pending_inbox
            ON metadata($_inboxPrefixExpression)
            WHERE $_inboxPrefixCondition
          ''');
          // Every recipient result recomputes the peer status for all
          // children of this logical file. Keep that read off the pages
          // containing the large per-recipient ciphertexts.
          await db.execute('''
            CREATE INDEX IF NOT EXISTS idx_ha_delivery_projection
            ON relay_ha_outbox(logical_message_id, sender_key_id,
                               recipient_key_id, delivery_state, storage_state)
          ''');
          await db.execute('DROP INDEX IF EXISTS idx_relay_ha_outbox_logical');
          // Install after any legacy counter backfill, also on existing v15
          // stores. Keep the two status indexes small as history grows.
          await db.execute('''
            CREATE INDEX IF NOT EXISTS idx_messages_peer_created
            ON messages(peer_key_id, created_at_unix_ms DESC)
          ''');
          await db.execute('''
            CREATE INDEX IF NOT EXISTS idx_messages_unread
            ON messages(direction, peer_key_id, conversation_id)
            WHERE is_read = 0
          ''');
          await db.execute('''
            CREATE INDEX IF NOT EXISTS idx_messages_pending
            ON messages(delivery_status, direction)
            WHERE delivery_status = '${AndroidDeliveryStatus.pending}'
          ''');
          await _normalizeMailboxReliability(
            db,
            DateTime.now().millisecondsSinceEpoch,
          );
        },
      ),
    );
  }

  Future<void> _addColumnIfMissing(
    DatabaseExecutor db,
    String table,
    String column,
    String definition,
  ) async {
    final columns = await db.rawQuery('PRAGMA table_info($table)');
    final exists = columns.any((row) => row['name']?.toString() == column);
    if (!exists) {
      await db.execute('ALTER TABLE $table ADD COLUMN $definition');
    }
  }

  Future<void> _createFileTransferTables(DatabaseExecutor db) async {
    await db.execute('''
      CREATE TABLE IF NOT EXISTS file_transfers (
        transfer_id TEXT PRIMARY KEY,
        message_envelope_id TEXT,
        direction TEXT NOT NULL,
        peer_key_id TEXT NOT NULL,
        peer_display_name TEXT NOT NULL,
        created_at_unix_ms INTEGER NOT NULL,
        message_counter INTEGER NOT NULL,
        filename TEXT NOT NULL,
        mime TEXT NOT NULL,
        total_size INTEGER NOT NULL,
        chunk_size INTEGER NOT NULL,
        chunk_count INTEGER NOT NULL,
        file_sha256 TEXT NOT NULL,
        manifest_envelope_id TEXT,
        manifest_envelope_b64 TEXT,
        manifest_json TEXT,
        status TEXT NOT NULL,
        saved_path TEXT
      )
    ''');
    await db.execute('''
      CREATE INDEX IF NOT EXISTS idx_file_transfers_message_envelope
      ON file_transfers(message_envelope_id)
    ''');
    await db.execute('''
      CREATE TABLE IF NOT EXISTS file_transfer_chunks (
        transfer_id TEXT NOT NULL,
        chunk_index INTEGER NOT NULL,
        chunk_sha256 TEXT NOT NULL,
        chunk_size INTEGER NOT NULL,
        envelope_id TEXT,
        envelope_b64 TEXT,
        chunk_data_b64 TEXT,
        PRIMARY KEY (transfer_id, chunk_index)
      )
    ''');
  }

  Future<void> _createSealedEnvelopeTable(DatabaseExecutor db) async {
    await db.execute('''
      CREATE TABLE IF NOT EXISTS sealed_envelopes (
        envelope_id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        recipient_key_id TEXT NOT NULL,
        recipient_display_name TEXT NOT NULL,
        created_at_unix_ms INTEGER NOT NULL,
        message_counter INTEGER NOT NULL,
        source_name TEXT,
        payload_size INTEGER NOT NULL,
        envelope_size INTEGER NOT NULL,
        path TEXT NOT NULL,
        uri TEXT,
        display_path TEXT,
        mime TEXT,
        size_bytes INTEGER,
        deleted_at_unix_ms INTEGER
      )
    ''');
    await db.execute('''
      CREATE INDEX IF NOT EXISTS idx_sealed_envelopes_created_at
      ON sealed_envelopes(created_at_unix_ms DESC)
    ''');
  }

  Future<void> _addSealedEnvelopeFileColumns(DatabaseExecutor db) async {
    await _addColumnIfMissing(db, 'sealed_envelopes', 'uri', 'uri TEXT');
    await _addColumnIfMissing(
      db,
      'sealed_envelopes',
      'display_path',
      'display_path TEXT',
    );
    await _addColumnIfMissing(db, 'sealed_envelopes', 'mime', 'mime TEXT');
    await _addColumnIfMissing(
      db,
      'sealed_envelopes',
      'size_bytes',
      'size_bytes INTEGER',
    );
  }

  Future<void> _addCachedFileDeletedColumns(DatabaseExecutor db) async {
    await _addColumnIfMissing(
      db,
      'messages',
      'attachment_deleted_at_unix_ms',
      'attachment_deleted_at_unix_ms INTEGER',
    );
    await _addColumnIfMissing(
      db,
      'sealed_envelopes',
      'deleted_at_unix_ms',
      'deleted_at_unix_ms INTEGER',
    );
  }

  Future<void> _createGroupTables(DatabaseExecutor db) async {
    await db.execute('''
      CREATE TABLE IF NOT EXISTS groups (
        group_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        owner_key_id TEXT NOT NULL,
        policy TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        created_at_unix_ms INTEGER NOT NULL,
        updated_at_unix_ms INTEGER NOT NULL,
        avatar_seed TEXT,
        is_active INTEGER NOT NULL DEFAULT 1
      )
    ''');
    await db.execute('''
      CREATE INDEX IF NOT EXISTS idx_groups_updated_at
      ON groups(updated_at_unix_ms DESC)
    ''');
    await db.execute('''
      CREATE TABLE IF NOT EXISTS group_members (
        group_id TEXT NOT NULL,
        key_id TEXT NOT NULL,
        display_name TEXT NOT NULL,
        contact_json TEXT NOT NULL,
        role TEXT NOT NULL,
        status TEXT NOT NULL,
        trust_state TEXT NOT NULL,
        invited_by_key_id TEXT,
        joined_at_unix_ms INTEGER,
        updated_at_unix_ms INTEGER NOT NULL,
        PRIMARY KEY (group_id, key_id)
      )
    ''');
    await db.execute('''
      CREATE INDEX IF NOT EXISTS idx_group_members_status
      ON group_members(group_id, status)
    ''');
    await db.execute('''
      CREATE TABLE IF NOT EXISTS group_events (
        event_id TEXT PRIMARY KEY,
        group_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        event_type TEXT NOT NULL,
        actor_key_id TEXT NOT NULL,
        created_at_unix_ms INTEGER NOT NULL,
        payload_json TEXT NOT NULL,
        signature TEXT NOT NULL DEFAULT ''
      )
    ''');
    await db.execute('''
      CREATE INDEX IF NOT EXISTS idx_group_events_group_created
      ON group_events(group_id, created_at_unix_ms ASC)
    ''');
  }

  Future<void> _createReceivedMessageCounterTable(DatabaseExecutor db) async {
    await db.execute('''
      CREATE TABLE IF NOT EXISTS received_message_counters (
        recipient_identity_key_id TEXT NOT NULL,
        sender_key_id TEXT NOT NULL,
        message_counter INTEGER NOT NULL,
        conversation_id TEXT NOT NULL,
        envelope_id TEXT NOT NULL,
        first_seen_at_unix_ms INTEGER NOT NULL,
        PRIMARY KEY (
          recipient_identity_key_id,
          sender_key_id,
          message_counter
        )
      )
    ''');
    await db.execute('''
      CREATE INDEX IF NOT EXISTS idx_received_message_counters_envelope
      ON received_message_counters(envelope_id)
    ''');
  }

  Future<void> _createPendingEnvelopeTable(DatabaseExecutor db) async {
    await db.execute('''
      CREATE TABLE IF NOT EXISTS pending_envelopes (
        envelope_id TEXT PRIMARY KEY,
        logical_message_id TEXT NOT NULL,
        logical_kind TEXT NOT NULL DEFAULT 'message',
        recipient_key_id TEXT NOT NULL,
        recipient_display_name TEXT NOT NULL,
        recipient_contact_json TEXT NOT NULL,
        envelope_b64 TEXT NOT NULL,
        created_at_unix_ms INTEGER NOT NULL,
        child_index INTEGER NOT NULL,
        child_count INTEGER NOT NULL,
        attempt_count INTEGER NOT NULL DEFAULT 0,
        next_attempt_at_unix_ms INTEGER,
        last_error TEXT,
        delivery_status TEXT NOT NULL,
        last_route TEXT
      )
    ''');
    await db.execute('''
      CREATE INDEX IF NOT EXISTS idx_pending_envelopes_logical
      ON pending_envelopes(logical_message_id, child_index)
    ''');
    await db.execute('''
      CREATE INDEX IF NOT EXISTS idx_pending_envelopes_status
      ON pending_envelopes(delivery_status, created_at_unix_ms)
    ''');
  }

  Future<void> _createMailboxReliabilityTables(DatabaseExecutor db) async {
    await db.execute('''
      CREATE TABLE IF NOT EXISTS mailbox_quarantine (
        envelope_id TEXT PRIMARY KEY,
        sender_key_id TEXT NOT NULL,
        reason_code TEXT NOT NULL,
        reason_detail TEXT NOT NULL,
        envelope_sha256 TEXT NOT NULL,
        envelope_size_bytes INTEGER NOT NULL,
        quarantined_at_unix_ms INTEGER NOT NULL,
        acknowledged_at_unix_ms INTEGER
      )
    ''');
    await db.execute('''
      CREATE INDEX IF NOT EXISTS idx_mailbox_quarantine_created
      ON mailbox_quarantine(quarantined_at_unix_ms DESC)
    ''');
    await db.execute('''
      CREATE TABLE IF NOT EXISTS deferred_mailbox_envelopes (
        envelope_id TEXT PRIMARY KEY,
        sender_key_id TEXT NOT NULL,
        envelope_b64 TEXT NOT NULL,
        reason_code TEXT NOT NULL,
        reason_detail TEXT NOT NULL,
        envelope_size_bytes INTEGER NOT NULL,
        first_deferred_at_unix_ms INTEGER NOT NULL,
        last_attempt_at_unix_ms INTEGER NOT NULL,
        attempt_count INTEGER NOT NULL DEFAULT 1
      )
    ''');
    await db.execute('''
      CREATE INDEX IF NOT EXISTS idx_deferred_mailbox_created
      ON deferred_mailbox_envelopes(first_deferred_at_unix_ms ASC)
    ''');
  }

  Future<void> _backfillReceivedMessageCounters(DatabaseExecutor db) async {
    await db.execute('''
      INSERT OR IGNORE INTO received_message_counters (
        recipient_identity_key_id,
        sender_key_id,
        message_counter,
        conversation_id,
        envelope_id,
        first_seen_at_unix_ms
      )
      SELECT
        '',
        peer_key_id,
        message_counter,
        conversation_id,
        envelope_id,
        created_at_unix_ms
      FROM messages
      WHERE direction = 'incoming'
        AND peer_key_id <> ''
        AND conversation_id <> ''
        AND message_counter > 0
    ''');
  }

  Future<void> _migrateReceivedMessageCountersToRecipientScope(
    DatabaseExecutor db,
  ) async {
    final columns = await db.rawQuery(
      'PRAGMA table_info(received_message_counters)',
    );
    if (columns.isEmpty) {
      await _createReceivedMessageCounterTable(db);
      await _backfillReceivedMessageCounters(db);
      return;
    }
    if (columns.any(
      (row) => row['name']?.toString() == 'recipient_identity_key_id',
    )) {
      return;
    }
    await db.execute(
      'ALTER TABLE received_message_counters '
      'RENAME TO received_message_counters_v10',
    );
    await db.execute(
      'DROP INDEX IF EXISTS idx_received_message_counters_envelope',
    );
    await _createReceivedMessageCounterTable(db);
    await db.execute('''
      INSERT OR IGNORE INTO received_message_counters (
        recipient_identity_key_id,
        sender_key_id,
        message_counter,
        conversation_id,
        envelope_id,
        first_seen_at_unix_ms
      )
      SELECT
        '',
        sender_key_id,
        message_counter,
        conversation_id,
        envelope_id,
        first_seen_at_unix_ms
      FROM received_message_counters_v10
    ''');
    await db.execute('DROP TABLE received_message_counters_v10');
  }

  Future<void> close() async {
    // Discard a pending key read. If native open already started, close its
    // handle below and prevent the previous attempt publishing it again.
    _initializing = null;
    final opening = _opening;
    _opening = null;
    final db = _db;
    _db = null;
    if (opening != null) {
      final opened = await opening;
      if (!identical(opened, db)) {
        await opened.close();
      }
    }
    await db?.close();
  }

  Database _getDb() {
    final db = _db;
    if (db == null) {
      throw StateError('Database has not been initialized. Call init() first.');
    }
    return db;
  }

  // Only batch adjacent reads. The caller can deactivate groups, load a page
  // and migrate the message counter between these two phases. apply() does
  // not start a transaction and the first query error aborts the batch.
  static const _contactOrder =
      "CASE WHEN remark IS NULL OR remark = '' THEN display_name ELSE remark END ASC";
  static const _groupOrder =
      "is_active DESC, CASE WHEN name IS NULL OR name = '' THEN group_id ELSE name END ASC";
  static const _groupMemberOrder =
      "group_id ASC, CASE role WHEN 'owner' THEN 0 ELSE 1 END ASC, display_name ASC";
  static const _sealHistoryOrder = 'created_at_unix_ms DESC';
  static const _defaultSealHistoryLimit = 100;

  static List<Map<String, Object?>> _refreshRows(Object? result) =>
      (result as List).cast<Map<String, Object?>>();

  Future<
    ({
      List<AndroidContactRecord> contacts,
      List<AndroidGroupRecord> groups,
      List<AndroidGroupMemberRecord> groupMembers,
    })
  >
  getChatDirectory() async {
    final batch = _getDb().batch()
      ..query('contacts', orderBy: _contactOrder)
      ..query('groups', orderBy: _groupOrder)
      ..query('group_members', orderBy: _groupMemberOrder);
    final results = await batch.apply();
    return (
      contacts: _refreshRows(results[0])
          .map(AndroidContactRecord.fromJson)
          .toList(),
      groups: _refreshRows(results[1])
          .map(AndroidGroupRecord.fromJson)
          .toList(),
      groupMembers: _refreshRows(results[2])
          .map(AndroidGroupMemberRecord.fromJson)
          .toList(),
    );
  }

  Future<
    ({
      Map<String, int> incomingCounts,
      Map<String, int> incomingConversationCounts,
      List<AndroidSealedEnvelopeRecord> sealHistory,
    })
  >
  getChatActivity() async {
    final batch = _getDb().batch()
      ..rawQuery(_incomingByPeerSql, _incomingArgs)
      ..rawQuery(_incomingByConversationSql, _incomingArgs)
      ..query(
        'sealed_envelopes',
        orderBy: _sealHistoryOrder,
        limit: _defaultSealHistoryLimit,
      );
    final results = await batch.apply();
    return (
      incomingCounts: _incomingCounts(_refreshRows(results[0]), 'peer_key_id'),
      incomingConversationCounts: _incomingCounts(
        _refreshRows(results[1]),
        'conversation_id',
      ),
      sealHistory: _refreshRows(results[2])
          .map(AndroidSealedEnvelopeRecord.fromJson)
          .toList(),
    );
  }

  // --- Contacts ---

  Future<List<AndroidContactRecord>> getContacts() async {
    final db = _getDb();
    final maps = await db.query('contacts', orderBy: _contactOrder);
    return maps.map((map) => AndroidContactRecord.fromJson(map)).toList();
  }

  Future<AndroidContactRecord?> getContact(String keyId) async {
    final db = _getDb();
    final maps = await db.query(
      'contacts',
      where: 'key_id = ?',
      whereArgs: [keyId],
    );
    if (maps.isEmpty) return null;
    return AndroidContactRecord.fromJson(maps.first);
  }

  /// Group membership and an already sealed fanout may retain an authenticated
  /// contact without adding it to the personal address book.
  Future<AndroidContactRecord?> getKnownContact(String keyId) async {
    final direct = await getContact(keyId);
    if (direct != null) return direct;
    final members = await _getDb().query(
      'group_members',
      where: "key_id = ? AND contact_json <> ''",
      whereArgs: [keyId],
      limit: 1,
    );
    if (members.isNotEmpty) {
      return AndroidGroupMemberRecord.fromJson(
        members.single,
      ).toContactRecord();
    }
    final pending = await _getDb().query(
      'pending_envelopes',
      where: "recipient_key_id = ? AND recipient_contact_json <> ''",
      whereArgs: [keyId],
      limit: 1,
    );
    return pending.isEmpty
        ? null
        : AndroidPendingEnvelopeRecord.fromJson(
            pending.single,
          ).toContactRecord();
  }

  Future<void> upsertContact(
    AndroidContactRecord contact, {
    String? authorDeviceId,
  }) => _getDb().transaction((txn) async {
    final rows = await txn.query(
      'contacts',
      where: 'key_id = ?',
      whereArgs: [contact.keyId],
    );
    final existing = rows.isEmpty
        ? null
        : AndroidContactRecord.fromJson(rows.single);
    final next = existing != null && !contact.hasRemark && existing.hasRemark
        ? contact.copyWith(remark: existing.remark)
        : contact;
    await txn.insert(
      'contacts',
      next.toJson(),
      conflictAlgorithm: ConflictAlgorithm.replace,
    );
    if (authorDeviceId != null) {
      await _touchMultiDeviceContactInExecutor(
        txn,
        contact.keyId,
        authorDeviceId,
      );
    }
  });

  Future<void> updateContactRemark({
    required String keyId,
    required String remark,
  }) async {
    final db = _getDb();
    await db.update(
      'contacts',
      {'remark': remark.trim().isEmpty ? null : remark.trim()},
      where: 'key_id = ?',
      whereArgs: [keyId],
    );
  }

  Future<int> deleteContact(String keyId) async {
    final db = _getDb();
    final normalizedKeyId = keyId.trim();
    if (normalizedKeyId.isEmpty) return 0;
    return db.delete(
      'contacts',
      where: 'key_id = ?',
      whereArgs: [normalizedKeyId],
    );
  }

  // --- Messages ---

  // The old table scan encountered ties in ascending rowid order. Preserve
  // that order before LIMIT/OFFSET and before reversing for the chat UI.
  static const _messagePageOrder = 'created_at_unix_ms DESC, rowid ASC';

  /// The visible page and its total must describe the same conversation and
  /// snapshot, even when another path imports messages while the UI refreshes.
  Future<({List<AndroidMessageRecord> messages, int total})> getChatPage({
    String? peerKeyId,
    String? groupId,
    required int limit,
  }) async {
    final page = await _readChatPage(
      peerKeyId: peerKeyId,
      groupId: groupId,
      limit: limit,
      includePending: false,
    );
    return (messages: page.messages, total: page.total);
  }

  /// Only a full refresh needs the two global pending counts.
  Future<({List<AndroidMessageRecord> messages, int total, int pendingCount})>
  getChatPageWithPending({
    String? peerKeyId,
    String? groupId,
    required int limit,
  }) => _readChatPage(
    peerKeyId: peerKeyId,
    groupId: groupId,
    limit: limit,
    includePending: true,
  );

  Future<({List<AndroidMessageRecord> messages, int total, int pendingCount})>
  _readChatPage({
    required String? peerKeyId,
    required String? groupId,
    required int limit,
    required bool includePending,
  }) async {
    final peer = peerKeyId?.trim() ?? '';
    final group = groupId?.trim() ?? '';
    if (peer.isEmpty == group.isEmpty || limit <= 0) {
      throw ArgumentError('Expected one conversation and a positive page size');
    }
    final where = group.isNotEmpty
        ? 'conversation_id = ?'
        : 'peer_key_id = ? AND conversation_id NOT IN (SELECT group_id FROM groups)';
    final args = [group.isNotEmpty ? group : peer];
    final batch = _getDb().batch();
    batch.query(
      'messages',
      where: where,
      whereArgs: args,
      orderBy: _messagePageOrder,
      limit: limit,
    );
    if (peer.isEmpty) {
      batch.rawQuery(
        'SELECT COUNT(*) AS total FROM messages WHERE $where',
        args,
      );
    } else {
      // With no groups the peer index alone covers the count. Test existence
      // inside this snapshot, including inactive groups, never from UI state.
      batch.rawQuery('''
        SELECT CASE WHEN EXISTS (SELECT 1 FROM groups)
          THEN (SELECT COUNT(*) FROM messages WHERE $where)
          ELSE (SELECT COUNT(*) FROM messages WHERE peer_key_id = ?)
        END AS total
      ''', [peer, peer]);
    }
    if (includePending) {
      batch.query(
        'messages',
        columns: _messageCountColumns,
        where: _pendingMessageWhere,
        whereArgs: _pendingMessageArgs,
      );
      batch.rawQuery(_pendingGroupControlSql, _pendingGroupControlArgs);
    }
    final results = await batch.commit();
    final rows = (results.first as List).cast<Map<Object?, Object?>>();
    List<Map<Object?, Object?>> counts(int index) =>
        (results[index] as List).cast<Map<Object?, Object?>>();
    return (
      messages: rows.reversed.map(AndroidMessageRecord.fromJson).toList(),
      total: counts(1).single['total'] as int,
      pendingCount: includePending
          ? _messageCount(counts(2).first['count']) + _groupControlCount(counts(3))
          : 0,
    );
  }

  Future<List<AndroidMessageRecord>> getMessages({
    String? peerKeyId,
    String? conversationId,
    bool excludeGroupConversations = false,
    int? limit,
    int? offset,
  }) async {
    final db = _getDb();
    final normalizedPeerKeyId = peerKeyId?.trim() ?? '';
    final normalizedConversationId = conversationId?.trim() ?? '';
    final clauses = <String>[];
    final args = <Object?>[];
    if (normalizedPeerKeyId.isNotEmpty) {
      clauses.add('peer_key_id = ?');
      args.add(normalizedPeerKeyId);
    }
    if (normalizedConversationId.isNotEmpty) {
      clauses.add('conversation_id = ?');
      args.add(normalizedConversationId);
    }
    if (excludeGroupConversations) {
      clauses.add('conversation_id NOT IN (SELECT group_id FROM groups)');
    }
    final maps = await db.query(
      'messages',
      where: clauses.isEmpty ? null : clauses.join(' AND '),
      whereArgs: args.isEmpty ? null : args,
      orderBy: _messagePageOrder,
      limit: limit,
      offset: offset,
    );
    // Note: main.dart expects messages sorted chronologically (ascending).
    // The UI reverses the list for rendering, but to keep existing ordering logic
    // we reverse the sorted list from DESC query to return it ASC.
    final list = maps.map((map) => AndroidMessageRecord.fromJson(map)).toList();
    return list.reversed.toList();
  }

  Future<int> getMessageCount({
    String? peerKeyId,
    String? conversationId,
    bool excludeGroupConversations = false,
  }) {
    final normalizedPeerKeyId = peerKeyId?.trim() ?? '';
    final normalizedConversationId = conversationId?.trim() ?? '';
    final clauses = <String>[];
    final args = <Object?>[];
    if (normalizedPeerKeyId.isNotEmpty) {
      clauses.add('peer_key_id = ?');
      args.add(normalizedPeerKeyId);
    }
    if (normalizedConversationId.isNotEmpty) {
      clauses.add('conversation_id = ?');
      args.add(normalizedConversationId);
    }
    if (excludeGroupConversations) {
      clauses.add('conversation_id NOT IN (SELECT group_id FROM groups)');
    }
    return _countMessages(
      where: clauses.isEmpty ? null : clauses.join(' AND '),
      whereArgs: args.isEmpty ? null : args,
    );
  }

  static const _incomingArgs = ['incoming'];
  static const _incomingByPeerSql = '''
      SELECT peer_key_id, COUNT(*) AS count
      FROM messages
      WHERE direction = ?
        AND is_read = 0
        AND conversation_id NOT IN (SELECT group_id FROM groups)
      GROUP BY peer_key_id
    ''';
  static const _incomingByConversationSql = '''
      SELECT conversation_id, COUNT(*) AS count
      FROM messages
      WHERE direction = ?
        AND is_read = 0
      GROUP BY conversation_id
    ''';

  static Map<String, int> _incomingCounts(
    List<Map<String, Object?>> maps,
    String key,
  ) {
    return {
      for (final map in maps)
        if ((map[key]?.toString() ?? '').isNotEmpty)
          map[key].toString(): map['count'] is int
              ? map['count'] as int
              : int.tryParse(map['count']?.toString() ?? '') ?? 0,
    };
  }

  Future<Map<String, int>> getIncomingMessageCountsByPeer() async {
    final maps = await _getDb().rawQuery(_incomingByPeerSql, _incomingArgs);
    return _incomingCounts(maps, 'peer_key_id');
  }

  Future<Map<String, int>> getIncomingMessageCountsByConversation() async {
    final maps = await _getDb().rawQuery(
      _incomingByConversationSql,
      _incomingArgs,
    );
    return _incomingCounts(maps, 'conversation_id');
  }

  Future<AndroidMessageRecord?> getMessage(String envelopeId) async {
    final db = _getDb();
    final maps = await db.query(
      'messages',
      where: 'envelope_id = ?',
      whereArgs: [envelopeId],
      limit: 1,
    );
    if (maps.isEmpty) return null;
    return AndroidMessageRecord.fromJson(maps.first);
  }

  Future<List<AndroidMessageRecord>> getPendingMessages() async {
    final db = _getDb();
    final maps = await db.query(
      'messages',
      where: 'direction = ? AND delivery_status = ?',
      whereArgs: ['outgoing', AndroidDeliveryStatus.pending],
      orderBy: 'created_at_unix_ms ASC, rowid ASC',
    );
    return maps.map((map) => AndroidMessageRecord.fromJson(map)).toList();
  }

  static const _messageCountColumns = ['COUNT(*) AS count'];
  static const _pendingMessageWhere = 'direction = ? AND delivery_status = ?';
  static const _pendingMessageArgs = ['outgoing', AndroidDeliveryStatus.pending];

  Future<int> getPendingMessageCount() => _countMessages(
    where: _pendingMessageWhere,
    whereArgs: _pendingMessageArgs,
  );

  Future<List<AndroidMessageRecord>> getServerMailboxMessages({
    int limit = 100,
  }) async {
    final db = _getDb();
    final maps = await db.query(
      'messages',
      where: 'direction = ? AND delivery_status = ?',
      whereArgs: ['outgoing', AndroidDeliveryStatus.serverMailbox],
      orderBy: 'created_at_unix_ms ASC',
      limit: limit,
    );
    return maps.map((map) => AndroidMessageRecord.fromJson(map)).toList();
  }

  Future<AndroidMessageRecord?> getLatestOutgoingMessage() async {
    final db = _getDb();
    final maps = await db.query(
      'messages',
      where: 'direction = ?',
      whereArgs: ['outgoing'],
      orderBy: 'created_at_unix_ms DESC',
      limit: 1,
    );
    if (maps.isEmpty) return null;
    return AndroidMessageRecord.fromJson(maps.first);
  }

  Future<bool> addMessage(
    AndroidMessageRecord message, {
    String? recipientIdentityKeyId,
    bool createRelayResult = false,
  }) async {
    final db = _getDb();
    return db.transaction(
      (txn) => _addMessageInExecutor(
        txn,
        message,
        recipientIdentityKeyId: recipientIdentityKeyId,
        createRelayResult: createRelayResult,
      ),
    );
  }

  Future<bool> _addMessageInExecutor(
    DatabaseExecutor txn,
    AndroidMessageRecord message, {
    String? recipientIdentityKeyId,
    bool createRelayResult = false,
  }) async {
    final existing = await txn.query(
      'messages',
      columns: ['envelope_id'],
      where: 'envelope_id = ?',
      whereArgs: [message.envelopeId],
      limit: 1,
    );
    if (existing.isNotEmpty) {
      return false;
    }
    if (message.direction == 'incoming') {
      final recipientKeyId = recipientIdentityKeyId?.trim() ?? '';
      if (recipientKeyId.isEmpty) {
        throw ArgumentError.value(
          recipientIdentityKeyId,
          'recipientIdentityKeyId',
          'is required for an incoming message',
        );
      }
      final counterInserted = await _recordReceivedMessageCounter(
        txn,
        message,
        recipientKeyId,
      );
      if (!counterInserted) {
        throw AndroidMessageCounterReplayException(
          '检测到重放计数器：${message.peerKeyId} / '
          '${message.messageCounter}。',
        );
      }
    }
    await txn.insert('messages', message.toJson());
    if (createRelayResult && message.direction == 'incoming') {
      await AndroidRelayHaStore.recordOutcomeInTransaction(
        txn,
        senderKeyId: message.peerKeyId,
        recipientKeyId: recipientIdentityKeyId!,
        envelopeId: message.envelopeId,
        envelopeBase64: message.opaqueEnvelopeBase64,
        receivedAt: message.createdAtUnixMs,
      );
    }
    return true;
  }

  Future<bool> _recordReceivedMessageCounter(
    DatabaseExecutor db,
    AndroidMessageRecord message,
    String recipientIdentityKeyId,
  ) async {
    final senderKeyId = message.peerKeyId.trim();
    final conversationId = message.conversationId.trim();
    if (!message.hasTrackableIncomingCounter) {
      return false;
    }
    final existing = await db.query(
      'received_message_counters',
      columns: ['envelope_id'],
      where:
          'recipient_identity_key_id = ? AND sender_key_id = ? AND message_counter = ?',
      whereArgs: [recipientIdentityKeyId, senderKeyId, message.messageCounter],
      limit: 1,
    );
    if (existing.isNotEmpty) return false;
    await db.insert('received_message_counters', {
      'recipient_identity_key_id': recipientIdentityKeyId,
      'sender_key_id': senderKeyId,
      'message_counter': message.messageCounter,
      'conversation_id': conversationId,
      'envelope_id': message.envelopeId,
      'first_seen_at_unix_ms': DateTime.now().millisecondsSinceEpoch,
    });
    return true;
  }

  Future<void> upsertMessage(AndroidMessageRecord message) async {
    final db = _getDb();
    await db.insert(
      'messages',
      message.toJson(),
      conflictAlgorithm: ConflictAlgorithm.replace,
    );
  }

  Future<void> updateMessageDelivery({
    required String envelopeId,
    required String deliveryStatus,
    String? deliveryDetail,
  }) async {
    final db = _getDb();
    await db.update(
      'messages',
      {
        'delivery_status': deliveryStatus,
        'delivery_detail': deliveryDetail,
        'delivery_updated_at_unix_ms': DateTime.now().millisecondsSinceEpoch,
      },
      where: 'envelope_id = ?',
      whereArgs: [envelopeId],
    );
  }

  static const _pendingRead = 'multi-device-read-pending:';
  static const _earlyRead = 'multi-device-read-early:';

  Future<List<String>> pendingReadIds() async {
    final rows = await _getDb().query('metadata', columns: ['key'],
        where: 'key GLOB ?', whereArgs: ['$_pendingRead*'], orderBy: 'rowid', limit: 128);
    return [for (final row in rows) (row['key'] as String).substring(_pendingRead.length)];
  }

  Future<void> _finishReadSync(DatabaseExecutor db, List<String> ids) async {
    if (ids.isEmpty) return;
    await db.delete('metadata', where: _metadataKeysWhere(ids.length),
        whereArgs: [for (final id in ids) '$_pendingRead$id']);
  }

  Future<void> finishReadSyncWithoutPeers(List<String> ids) =>
      _finishReadSync(_getDb(), ids);

  Future<int> markIncomingMessagesRead({
    String? peerKeyId,
    String? conversationId,
    String? localAccountId,
  }) async {
    final normalizedPeerKeyId = peerKeyId?.trim() ?? '';
    final normalizedConversationId = conversationId?.trim() ?? '';
    if (normalizedPeerKeyId.isEmpty && normalizedConversationId.isEmpty) {
      throw const FormatException(
        'read marker requires a peer or conversation',
      );
    }
    final clauses = <String>['direction = ?', 'is_read = 0'];
    final args = <Object?>['incoming'];
    if (normalizedPeerKeyId.isNotEmpty) {
      clauses.add('peer_key_id = ?');
      clauses.add('conversation_id NOT IN (SELECT group_id FROM groups)');
      args.add(normalizedPeerKeyId);
    }
    if (normalizedConversationId.isNotEmpty) {
      clauses.add('conversation_id = ?');
      args.add(normalizedConversationId);
    }
    final db = _getDb();
    if (localAccountId != null && normalizedPeerKeyId.isNotEmpty) {
      return db.transaction((txn) async {
        final rows = await txn.query('messages', columns: ['envelope_id'],
            where: clauses.join(' AND '), whereArgs: args);
        if (rows.isEmpty) return 0;
        final batch = txn.batch();
        for (final row in rows) {
          final id = row['envelope_id'] as String;
          if (isMultiDeviceReadId(id, localAccountId) && id.startsWith('$normalizedPeerKeyId:')) {
            batch.insert('metadata', {'key': '$_pendingRead$id', 'value': '1'},
                conflictAlgorithm: ConflictAlgorithm.ignore);
          }
        }
        await batch.commit(noResult: true);
        return txn.update('messages', {'is_read': 1},
            where: clauses.join(' AND '), whereArgs: args);
      });
    }
    return db.update(
      'messages',
      {'is_read': 1},
      where: clauses.join(' AND '),
      whereArgs: args,
    );
  }

  Future<void> stageOutboundEnvelopeBatch({
    required AndroidMessageRecord logicalMessage,
    required List<AndroidPendingEnvelopeRecord> children,
    required AndroidGroupAudience audience,
    required int partsPerMember,
    AndroidGroupEventRecord? groupEvent,
  }) async {
    final group = audience.group;
    if (logicalMessage.conversationId != group.groupId ||
        logicalMessage.peerKeyId != group.groupId ||
        logicalMessage.direction != 'outgoing' ||
        partsPerMember < 1 ||
        children.length != partsPerMember * audience.recipients.length ||
        (groupEvent != null &&
            (groupEvent.groupId != group.groupId ||
                groupEvent.type != 'group_message' ||
                groupEvent.actorKeyId != audience.selfKeyId ||
                groupEvent.epoch != group.epoch ||
                partsPerMember != 1))) {
      audience.changed();
    }
    final sealed = List<AndroidPendingEnvelopeRecord>.unmodifiable(children);
    for (var i = 0; i < sealed.length; i++) {
      final target = audience.recipients[i ~/ partsPerMember];
      final child = sealed[i];
      if (child.recipientKeyId != target.keyId ||
          child.recipientContactJson != target.contactJson ||
          child.childIndex != i ||
          child.envelopeId.isEmpty) {
        audience.changed();
      }
    }
    if (children.isEmpty) {
      throw ArgumentError.value(children, 'children', 'must not be empty');
    }
    final logicalMessageId = logicalMessage.envelopeId.trim();
    if (logicalMessageId.isEmpty ||
        children.any(
          (child) =>
              child.logicalMessageId != logicalMessageId ||
              child.logicalKind != AndroidPendingEnvelopeKind.message ||
              child.childCount != children.length ||
              child.childIndex < 0 ||
              child.childIndex >= children.length,
        ) ||
        children.map((child) => child.envelopeId).toSet().length !=
            children.length) {
      throw const FormatException(
        'outbound envelope batch metadata is invalid',
      );
    }

    final db = _getDb();
    await db.transaction((txn) async {
      await audience.verify(txn);
      await txn.insert(
        'messages',
        logicalMessage.toJson(),
      );
      if (groupEvent != null) {
        await txn.insert(
          'group_events',
          groupEvent.toJson(),
          conflictAlgorithm: ConflictAlgorithm.ignore,
        );
      }
      for (final child in sealed) {
        await txn.insert(
          'pending_envelopes',
          child.toJson(),
        );
      }
      audience.checkSession();
    });
  }

  String get privateSealDirectory => dirname(_getDb().path);

  /// The publish callback only talks to the file bridge. It must not call
  /// back into the database while membership changes are serialized.
  Future<AndroidSealedEnvelopeRecord> publishGroupSeal({
    required AndroidGroupAudience audience,
    required Future<AndroidSealedEnvelopeRecord> Function() publish,
  }) => _getDb().transaction((txn) async {
    await audience.verify(txn);
    final record = await publish();
    audience.checkSession();
    if (record.recipientKeyId != audience.group.groupId ||
        (record.kind != 'group_file' && record.kind != 'group_text') ||
        record.envelopeId.isEmpty ||
        record.envelopeSize <= 0) {
      audience.changed();
    }
    await txn.insert('sealed_envelopes', record.toJson());
    audience.checkSession();
    return record;
  }, exclusive: true);

  Future<void> stageGroupControlTransition({
    required AndroidGroupRecord group,
    required List<AndroidGroupMemberRecord> members,
    required AndroidGroupEventRecord event,
    required List<AndroidPendingEnvelopeRecord> children,
  }) async {
    // The caller may retain and mutate its lists while SQLite is awaiting
    // the writer lock. Stage the very same rows validated below.
    members = List.unmodifiable(members);
    children = List.unmodifiable(children);
    final logicalMessageId = 'group-event:${event.eventId}';
    final memberKeys = members.map((member) => member.keyId).toSet();
    final childrenValid =
        children.isEmpty ||
        (children.every(
              (child) =>
                  child.logicalMessageId == logicalMessageId &&
                  child.envelopeBase64.isNotEmpty &&
                  child.logicalKind ==
                      AndroidPendingEnvelopeKind.groupControl &&
                  child.childCount == children.length &&
                  child.childIndex >= 0 &&
                  child.childIndex < children.length &&
                  memberKeys.contains(child.recipientKeyId),
            ) &&
            children.map((child) => child.childIndex).toSet().length ==
                children.length);
    if (group.groupId.trim().isEmpty ||
        event.eventId.trim().isEmpty ||
        event.groupId != group.groupId ||
        event.epoch != group.epoch ||
        members.isEmpty ||
        members.any((member) => member.groupId != group.groupId) ||
        memberKeys.length != members.length ||
        !childrenValid) {
      throw const FormatException(
        'group control transition metadata is invalid',
      );
    }

    final db = _getDb();
    await db.transaction((txn) async {
      await verifyOutboundGroupControl(
        txn,
        group,
        members,
        event,
        children.map(
          (child) => (
            envelopeId: child.envelopeId,
            recipientKeyId: child.recipientKeyId,
            recipientContactJson: child.recipientContactJson,
          ),
        ),
      );
      await txn.insert(
        'groups',
        group.toJson(),
        conflictAlgorithm: ConflictAlgorithm.replace,
      );
      for (final member in members) {
        await txn.insert(
          'group_members',
          member.toJson(),
          conflictAlgorithm: ConflictAlgorithm.replace,
        );
      }
      await txn.insert(
        'group_events',
        event.toJson(),
        conflictAlgorithm: ConflictAlgorithm.abort,
      );
      for (final child in children) {
        await txn.insert(
          'pending_envelopes',
          child.toJson(),
          conflictAlgorithm: ConflictAlgorithm.abort,
        );
      }
    });
  }

  /// Group effects, the visible event and the replay counter commit together.
  /// A failed import must not advance the epoch used by the causal retry queue.
  Future<bool> importGroupControlTransition({
    required AndroidGroupRecord group,
    required List<AndroidGroupMemberRecord> members,
    required AndroidGroupEventRecord event,
    required AndroidMessageRecord message,
    required String recipientIdentityKeyId,
    bool createRelayResult = false,
  }) async {
    members = List.unmodifiable(members);
    if (event.groupId != group.groupId ||
        event.epoch != group.epoch ||
        event.actorKeyId != message.peerKeyId ||
        event.actorKeyId == recipientIdentityKeyId ||
        message.direction != 'incoming' ||
        members.any((member) => member.groupId != group.groupId)) {
      throw const AndroidInvalidEnvelopePayloadException('群组入站事务的群或消息标识不一致。');
    }
    return _getDb().transaction((txn) async {
      final inserted = await _addMessageInExecutor(
        txn,
        message,
        recipientIdentityKeyId: recipientIdentityKeyId,
        createRelayResult: createRelayResult,
      );
      if (!inserted) return false;
      final existingEvents = await txn.query(
        'group_events',
        where: 'event_id = ?',
        whereArgs: [event.eventId],
        limit: 1,
      );
      if (existingEvents.isNotEmpty) {
        final existing = AndroidGroupEventRecord.fromJson(existingEvents.first);
        if (existing.groupId != event.groupId ||
            existing.epoch != event.epoch ||
            existing.type != event.type ||
            existing.actorKeyId != event.actorKeyId ||
            existing.createdAtUnixMs != event.createdAtUnixMs ||
            existing.signature != event.signature ||
            existing.payloadJson != event.payloadJson) {
          throw const AndroidInvalidEnvelopePayloadException(
            '同一群事件 id 对应不同的已签名事件。',
          );
        }
        // A stable event can arrive over more than one transport. Preserve
        // its replay record without reapplying an older membership snapshot.
        return true;
      }
      final prior = await txn.query(
        'groups',
        columns: [
          'policy',
          'owner_key_id',
          'epoch',
          'is_active',
          'updated_at_unix_ms',
        ],
        where: 'group_id = ?',
        whereArgs: [group.groupId],
      );
      if (prior.isNotEmpty &&
          (prior.single['policy'] != group.policy ||
              prior.single['owner_key_id'] != group.ownerKeyId ||
              (prior.single['epoch'] as int) > group.epoch)) {
        throw const AndroidInvalidEnvelopePayloadException('群组状态已变化。');
      }
      // A message is never authority to restore a previous roster. P2P
      // and mailbox imports may have interleaved since the initial lookup.
      if (event.type == 'group_message') {
        final active = await txn.query(
          'group_members',
          columns: ['key_id'],
          where: 'group_id = ? AND status = ? AND key_id IN (?, ?)',
          whereArgs: [
            group.groupId,
            AndroidGroupMemberStatus.active,
            recipientIdentityKeyId,
            message.peerKeyId,
          ],
        );
        if (prior.isEmpty ||
            prior.single['is_active'] != 1 ||
            prior.single['epoch'] != group.epoch ||
            event.actorKeyId != message.peerKeyId ||
            active.length != 2) {
          throw const AndroidInvalidEnvelopePayloadException('群组或成员已失效。');
        }
        await txn.insert('group_events', event.toJson());
        return true;
      }
      await verifyInboundGroupControl(
        txn,
        group,
        members,
        event,
        recipientIdentityKeyId,
      );
      // Membership is portable, but fingerprint confirmation belongs to
      // this device. Resolve it at commit, even if a remote event claims trust.
      final verified = group.policy == AndroidGroupPolicy.verified;
      final local = <String, AndroidGroupMemberRecord>{};
      if (verified && prior.isNotEmpty) {
        for (final row in await txn.query(
          'group_members',
          where: 'group_id = ?',
          whereArgs: [group.groupId],
        )) {
          final member = AndroidGroupMemberRecord.fromJson(row);
          if (!_departed(member)) local[member.keyId] = member;
        }
      }
      String localTrust(AndroidGroupMemberRecord member) {
        if (_departed(member)) return AndroidGroupTrustState.unverified;
        if (member.keyId == recipientIdentityKeyId) {
          return AndroidGroupTrustState.verified;
        }
        if (prior.isEmpty &&
            event.type == 'group_invite' &&
            event.epoch == 1 &&
            group.epoch == 1 &&
            event.actorKeyId == group.ownerKeyId &&
            member.keyId == group.ownerKeyId &&
            member.isOwner &&
            member.isActive) {
          return AndroidGroupTrustState.inviter;
        }
        final previous = local[member.keyId];
        return previous != null && previous.contactJson == member.contactJson
            ? previous.trustState
            : AndroidGroupTrustState.unverified;
      }

      final parallelAccept =
          event.type == 'member_accepted' &&
          prior.isNotEmpty &&
          prior.single['epoch'] == group.epoch;
      final committed = parallelAccept
          ? group.copyWith(
              updatedAtUnixMs: max(
                prior.single['updated_at_unix_ms'] as int,
                group.updatedAtUnixMs,
              ),
            )
          : group;
      await txn.insert(
        'groups',
        committed.toJson(),
        conflictAlgorithm: ConflictAlgorithm.replace,
      );
      for (final member in members) {
        if (parallelAccept && member.keyId != event.actorKeyId) continue;
        await txn.insert(
          'group_members',
          verified
              ? member.copyWith(trustState: localTrust(member)).toJson()
              : member.toJson(),
          conflictAlgorithm: ConflictAlgorithm.replace,
        );
      }
      await txn.insert('group_events', event.toJson());
      return true;
    });
  }

  Future<String> logicalMessageIdForEnvelope(String envelopeId) async {
    final db = _getDb();
    final pending = await db.query(
      'pending_envelopes',
      columns: ['logical_message_id'],
      where: 'envelope_id = ?',
      whereArgs: [envelopeId],
      limit: 1,
    );
    if (pending.isNotEmpty) {
      return pending.single['logical_message_id'] as String;
    }
    final transfer = await db.rawQuery(
      '''
      SELECT message_envelope_id FROM file_transfers
      WHERE manifest_envelope_id = ? OR transfer_id IN
        (SELECT transfer_id FROM file_transfer_chunks WHERE envelope_id = ?)
      LIMIT 1
    ''',
      [envelopeId, envelopeId],
    );
    return transfer.isNotEmpty &&
            transfer.single['message_envelope_id'] is String
        ? transfer.single['message_envelope_id'] as String
        : envelopeId;
  }

  Future<List<AndroidPendingEnvelopeRecord>> getPendingEnvelopes() async {
    final db = _getDb();
    final maps = await db.query(
      'pending_envelopes',
      where: 'delivery_status = ? AND envelope_b64 <> ?',
      whereArgs: [AndroidDeliveryStatus.pending, ''],
      orderBy: 'created_at_unix_ms ASC, child_index ASC',
    );
    return maps
        .map((map) => AndroidPendingEnvelopeRecord.fromJson(map))
        .toList(growable: false);
  }

  Future<List<AndroidPendingEnvelopeRecord>> getOutboundEnvelopeBatch(
    String logicalMessageId,
  ) async {
    final db = _getDb();
    final maps = await db.query(
      'pending_envelopes',
      where: 'logical_message_id = ?',
      whereArgs: [logicalMessageId],
      orderBy: 'child_index ASC',
    );
    return maps
        .map((map) => AndroidPendingEnvelopeRecord.fromJson(map))
        .toList(growable: false);
  }

  Future<Set<String>> getStagedOutboundLogicalMessageIds() async {
    final db = _getDb();
    final maps = await db.query(
      'pending_envelopes',
      columns: ['logical_message_id'],
      distinct: true,
    );
    return maps
        .map((map) => map['logical_message_id']?.toString().trim() ?? '')
        .where((id) => id.isNotEmpty)
        .toSet();
  }

  static const _pendingGroupControlSql = '''
    SELECT COUNT(DISTINCT logical_message_id) AS total
    FROM pending_envelopes
    WHERE logical_kind = ? AND delivery_status = ? AND envelope_b64 <> ''
  ''';
  static const _pendingGroupControlArgs = [
    AndroidPendingEnvelopeKind.groupControl,
    AndroidDeliveryStatus.pending,
  ];

  Future<int> getPendingGroupControlCount() async {
    final rows = await _getDb().rawQuery(
      _pendingGroupControlSql,
      _pendingGroupControlArgs,
    );
    return _groupControlCount(rows);
  }

  static int _groupControlCount(List<Map<Object?, Object?>> rows) {
    if (rows.isEmpty) return 0;
    return (rows.first['total'] as num?)?.toInt() ?? 0;
  }

  Future<void> updatePendingEnvelopeDelivery({
    required String envelopeId,
    required String deliveryStatus,
    required String detail,
    required String route,
  }) async {
    final db = _getDb();
    final pending = deliveryStatus == AndroidDeliveryStatus.pending;
    await db.rawUpdate(
      '''
      UPDATE pending_envelopes
      SET attempt_count = attempt_count + 1,
          next_attempt_at_unix_ms = ?,
          last_error = ?,
          delivery_status = ?,
          last_route = ?,
          envelope_b64 = CASE WHEN ? THEN envelope_b64 ELSE '' END
      WHERE envelope_id = ?
      ''',
      [
        pending
            ? DateTime.now()
                  .add(const Duration(seconds: 30))
                  .millisecondsSinceEpoch
            : null,
        pending ? detail : null,
        deliveryStatus,
        route,
        pending ? 1 : 0,
        envelopeId,
      ],
    );
  }

  Future<int> deleteOutboundEnvelopeBatch(String logicalMessageId) async {
    final db = _getDb();
    return db.delete(
      'pending_envelopes',
      where: 'logical_message_id = ?',
      whereArgs: [logicalMessageId],
    );
  }

  Future<AndroidMailboxReliabilityNormalization> pruneMailboxReliability({
    int? nowUnixMs,
  }) {
    return _normalizeMailboxReliability(
      _getDb(),
      nowUnixMs ?? DateTime.now().millisecondsSinceEpoch,
    );
  }

  Future<AndroidMailboxQuarantineRecord?> getMailboxQuarantine(
    String envelopeId,
  ) async {
    final db = _getDb();
    final rows = await db.query(
      'mailbox_quarantine',
      where: 'envelope_id = ?',
      whereArgs: [envelopeId],
      limit: 1,
    );
    return rows.isEmpty
        ? null
        : AndroidMailboxQuarantineRecord.fromJson(rows.first);
  }

  Future<AndroidDeferredMailboxEnvelopeRecord?> getDeferredMailboxEnvelope(
    String envelopeId,
  ) async {
    final db = _getDb();
    final rows = await db.query(
      'deferred_mailbox_envelopes',
      where: 'envelope_id = ?',
      whereArgs: [envelopeId],
      limit: 1,
    );
    return rows.isEmpty
        ? null
        : AndroidDeferredMailboxEnvelopeRecord.fromJson(rows.first);
  }

  Future<List<AndroidDeferredMailboxEnvelopeRecord>>
  getDeferredMailboxEnvelopes() async {
    final db = _getDb();
    final rows = await db.query(
      'deferred_mailbox_envelopes',
      orderBy: 'first_deferred_at_unix_ms ASC, envelope_id ASC',
    );
    return rows
        .map(AndroidDeferredMailboxEnvelopeRecord.fromJson)
        .toList(growable: false);
  }

  Future<void> addMailboxQuarantine({
    required String envelopeId,
    required String senderKeyId,
    required String reasonCode,
    required String reasonDetail,
    required String envelopeBase64,
    required int quarantinedAtUnixMs,
    bool alreadyAcknowledged = false,
    String? recipientIdentityKeyId,
  }) async {
    final record = AndroidMailboxQuarantineRecord(
      envelopeId: envelopeId,
      senderKeyId: senderKeyId,
      reasonCode: reasonCode,
      reasonDetail: sanitizeAndroidMailboxFailureDetail(reasonDetail),
      envelopeSha256: androidMailboxEnvelopeSha256(envelopeBase64),
      envelopeSizeBytes: androidMailboxEnvelopeSizeBytes(envelopeBase64),
      quarantinedAtUnixMs: quarantinedAtUnixMs,
      acknowledgedAtUnixMs: alreadyAcknowledged ? quarantinedAtUnixMs : null,
    );
    final db = _getDb();
    await db.transaction((txn) async {
      await txn.insert(
        'mailbox_quarantine',
        record.toJson(),
        conflictAlgorithm: ConflictAlgorithm.replace,
      );
      await _normalizeMailboxReliabilityInExecutor(txn, quarantinedAtUnixMs);
      if (recipientIdentityKeyId != null) {
        await AndroidRelayHaStore.recordOutcomeInTransaction(
          txn,
          senderKeyId: senderKeyId,
          recipientKeyId: recipientIdentityKeyId,
          envelopeId: envelopeId,
          envelopeBase64: envelopeBase64,
          receivedAt: quarantinedAtUnixMs,
          outcome: 'rejected',
          reasonCode: reasonCode.toUpperCase(),
        );
      }
    });
  }

  Future<bool> stageDeferredMailboxEnvelope({
    required String envelopeId,
    required String senderKeyId,
    required String envelopeBase64,
    required String reasonCode,
    required String reasonDetail,
    required int nowUnixMs,
    String? recipientIdentityKeyId,
  }) async {
    final size = androidMailboxEnvelopeSizeBytes(envelopeBase64);
    final db = _getDb();
    return db.transaction((txn) async {
      if (size <= 0 || size > androidMaximumDeferredMailboxEnvelopeBytes) {
        final quarantine = AndroidMailboxQuarantineRecord(
          envelopeId: envelopeId,
          senderKeyId: senderKeyId,
          reasonCode: 'deferred_payload_too_large',
          reasonDetail: sanitizeAndroidMailboxFailureDetail(
            '需要因果前置的 mailbox 信封为 $size bytes，超过 '
            '$androidMaximumDeferredMailboxEnvelopeBytes bytes 上限。',
          ),
          envelopeSha256: androidMailboxEnvelopeSha256(envelopeBase64),
          envelopeSizeBytes: size,
          quarantinedAtUnixMs: nowUnixMs,
        );
        await txn.insert(
          'mailbox_quarantine',
          quarantine.toJson(),
          conflictAlgorithm: ConflictAlgorithm.replace,
        );
        await _normalizeMailboxReliabilityInExecutor(txn, nowUnixMs);
        return false;
      }

      final existingRows = await txn.query(
        'deferred_mailbox_envelopes',
        where: 'envelope_id = ?',
        whereArgs: [envelopeId],
        limit: 1,
      );
      final existing = existingRows.isEmpty
          ? null
          : AndroidDeferredMailboxEnvelopeRecord.fromJson(existingRows.first);
      final record = existing == null
          ? AndroidDeferredMailboxEnvelopeRecord(
              envelopeId: envelopeId,
              senderKeyId: senderKeyId,
              envelopeBase64: envelopeBase64,
              reasonCode: reasonCode,
              reasonDetail: sanitizeAndroidMailboxFailureDetail(reasonDetail),
              envelopeSizeBytes: size,
              firstDeferredAtUnixMs: nowUnixMs,
              lastAttemptAtUnixMs: nowUnixMs,
            )
          : existing.copyWith(
              senderKeyId: senderKeyId,
              envelopeBase64: envelopeBase64,
              reasonCode: reasonCode,
              reasonDetail: sanitizeAndroidMailboxFailureDetail(reasonDetail),
              envelopeSizeBytes: size,
              lastAttemptAtUnixMs: nowUnixMs,
              attemptCount: existing.attemptCount >= 0x7fffffff
                  ? 0x7fffffff
                  : existing.attemptCount + 1,
            );
      await txn.insert(
        'deferred_mailbox_envelopes',
        record.toJson(),
        conflictAlgorithm: ConflictAlgorithm.replace,
      );
      await _normalizeMailboxReliabilityInExecutor(txn, nowUnixMs);
      final retained = await txn.query(
        'deferred_mailbox_envelopes',
        columns: ['envelope_id'],
        where: 'envelope_id = ?',
        whereArgs: [envelopeId],
        limit: 1,
      );
      if (retained.isNotEmpty && recipientIdentityKeyId != null) {
        await AndroidRelayHaStore.recordOutcomeInTransaction(
          txn,
          senderKeyId: senderKeyId,
          recipientKeyId: recipientIdentityKeyId,
          envelopeId: envelopeId,
          envelopeBase64: envelopeBase64,
          receivedAt: nowUnixMs,
          outcome: 'deferred',
          reasonCode: 'MISSING_PREREQUISITE',
        );
      }
      return retained.isNotEmpty;
    });
  }

  Future<void> deleteDeferredMailboxEnvelope(String envelopeId) async {
    await _getDb().delete(
      'deferred_mailbox_envelopes',
      where: 'envelope_id = ?',
      whereArgs: [envelopeId],
    );
  }

  Future<void> updateDeferredMailboxFailure({
    required AndroidDeferredMailboxEnvelopeRecord record,
    required String reasonCode,
    required String reasonDetail,
    required int attemptedAtUnixMs,
  }) async {
    await _getDb().update(
      'deferred_mailbox_envelopes',
      {
        'reason_code': reasonCode,
        'reason_detail': sanitizeAndroidMailboxFailureDetail(reasonDetail),
        'last_attempt_at_unix_ms': attemptedAtUnixMs,
        'attempt_count': record.attemptCount >= 0x7fffffff
            ? 0x7fffffff
            : record.attemptCount + 1,
      },
      where: 'envelope_id = ?',
      whereArgs: [record.envelopeId],
    );
  }

  Future<void> moveDeferredMailboxEnvelopeToQuarantine({
    required AndroidDeferredMailboxEnvelopeRecord record,
    required String reasonCode,
    required String reasonDetail,
    required int quarantinedAtUnixMs,
    String? recipientIdentityKeyId,
  }) async {
    final quarantine = AndroidMailboxQuarantineRecord(
      envelopeId: record.envelopeId,
      senderKeyId: record.senderKeyId,
      reasonCode: reasonCode,
      reasonDetail: sanitizeAndroidMailboxFailureDetail(reasonDetail),
      envelopeSha256: androidMailboxEnvelopeSha256(record.envelopeBase64),
      envelopeSizeBytes: androidMailboxEnvelopeSizeBytes(record.envelopeBase64),
      quarantinedAtUnixMs: quarantinedAtUnixMs,
      acknowledgedAtUnixMs: quarantinedAtUnixMs,
    );
    final db = _getDb();
    await db.transaction((txn) async {
      await txn.delete(
        'deferred_mailbox_envelopes',
        where: 'envelope_id = ?',
        whereArgs: [record.envelopeId],
      );
      await txn.insert(
        'mailbox_quarantine',
        quarantine.toJson(),
        conflictAlgorithm: ConflictAlgorithm.replace,
      );
      await _normalizeMailboxReliabilityInExecutor(txn, quarantinedAtUnixMs);
      if (recipientIdentityKeyId != null) {
        await AndroidRelayHaStore.recordOutcomeInTransaction(
          txn,
          senderKeyId: record.senderKeyId,
          recipientKeyId: recipientIdentityKeyId,
          envelopeId: record.envelopeId,
          envelopeBase64: record.envelopeBase64,
          receivedAt: quarantinedAtUnixMs,
          outcome: 'rejected',
          reasonCode: reasonCode.toUpperCase(),
        );
      }
    });
  }

  Future<void> markMailboxQuarantineAcknowledged({
    required Iterable<String> envelopeIds,
    required int acknowledgedAtUnixMs,
  }) async {
    final ids = envelopeIds
        .map((id) => id.trim())
        .where((id) => id.isNotEmpty)
        .toSet()
        .toList(growable: false);
    if (ids.isEmpty) return;
    await _getDb().update(
      'mailbox_quarantine',
      {'acknowledged_at_unix_ms': acknowledgedAtUnixMs},
      where: 'envelope_id IN (${List.filled(ids.length, '?').join(',')})',
      whereArgs: ids,
    );
  }

  Future<AndroidMailboxReliabilityNormalization> _normalizeMailboxReliability(
    Database db,
    int nowUnixMs,
  ) {
    return db.transaction(
      (txn) => _normalizeMailboxReliabilityInExecutor(txn, nowUnixMs),
    );
  }

  Future<AndroidMailboxReliabilityNormalization>
  _normalizeMailboxReliabilityInExecutor(
    DatabaseExecutor db,
    int nowUnixMs,
  ) async {
    final quarantineRows = await db.query('mailbox_quarantine');
    final deferredRows = await db.query('deferred_mailbox_envelopes');
    final normalized = normalizeAndroidMailboxReliability(
      quarantine: quarantineRows.map(AndroidMailboxQuarantineRecord.fromJson),
      deferred: deferredRows.map(AndroidDeferredMailboxEnvelopeRecord.fromJson),
      nowUnixMs: nowUnixMs,
    );
    final quarantineById = {
      for (final row in quarantineRows)
        row['envelope_id']: AndroidMailboxQuarantineRecord.fromJson(row),
    };
    final retainedQuarantineIds = normalized.quarantine
        .map((record) => record.envelopeId)
        .toSet();
    final retainedDeferredIds = normalized.deferred
        .map((record) => record.envelopeId)
        .toSet();
    for (final row in quarantineRows) {
      if (!retainedQuarantineIds.contains(row['envelope_id'])) {
        await db.delete(
          'mailbox_quarantine',
          where: 'envelope_id = ?',
          whereArgs: [row['envelope_id']],
        );
      }
    }
    for (final row in deferredRows) {
      if (!retainedDeferredIds.contains(row['envelope_id'])) {
        final outcomes = await db.query(
          'relay_ha_result_outbox',
          columns: ['recipient_key_id'],
          where:
              "sender_key_id = ? AND envelope_id = ? AND outcome = 'deferred'",
          whereArgs: [row['sender_key_id'], row['envelope_id']],
        );
        for (final outcome in outcomes) {
          await AndroidRelayHaStore.recordOutcomeInTransaction(
            db,
            senderKeyId: row['sender_key_id'] as String,
            recipientKeyId: outcome['recipient_key_id'] as String,
            envelopeId: row['envelope_id'] as String,
            envelopeBase64: row['envelope_b64'] as String,
            receivedAt: nowUnixMs,
            outcome: 'rejected',
            reasonCode: 'DEFERRED_RETENTION_ENDED',
          );
        }
        await db.delete(
          'deferred_mailbox_envelopes',
          where: 'envelope_id = ?',
          whereArgs: [row['envelope_id']],
        );
      }
    }
    for (final record in normalized.quarantine) {
      final existing = quarantineById[record.envelopeId];
      if (existing != null &&
          jsonEncode(existing.toJson()) == jsonEncode(record.toJson())) {
        continue;
      }
      await db.insert(
        'mailbox_quarantine',
        record.toJson(),
        conflictAlgorithm: ConflictAlgorithm.replace,
      );
    }
    return normalized;
  }

  Future<int> deleteMessages(List<String> envelopeIds) async {
    final normalizedIds = envelopeIds
        .map((id) => id.trim())
        .where((id) => id.isNotEmpty)
        .toSet()
        .toList(growable: false);
    if (normalizedIds.isEmpty) return 0;

    final db = _getDb();
    final placeholders = List.filled(normalizedIds.length, '?').join(',');
    return db.transaction((txn) async {
      final transfers = await txn.query(
        'file_transfers',
        columns: ['transfer_id'],
        where:
            'message_envelope_id IN ($placeholders) OR manifest_envelope_id IN ($placeholders)',
        whereArgs: [...normalizedIds, ...normalizedIds],
      );
      final transferIds = transfers
          .map((map) => map['transfer_id']?.toString() ?? '')
          .where((id) => id.isNotEmpty)
          .toSet()
          .toList(growable: false);
      if (transferIds.isNotEmpty) {
        final transferPlaceholders = List.filled(
          transferIds.length,
          '?',
        ).join(',');
        await txn.delete(
          'file_transfer_chunks',
          where: 'transfer_id IN ($transferPlaceholders)',
          whereArgs: transferIds,
        );
        await txn.delete(
          'file_transfers',
          where: 'transfer_id IN ($transferPlaceholders)',
          whereArgs: transferIds,
        );
      }
      await txn.delete(
        'pending_envelopes',
        where: 'logical_message_id IN ($placeholders)',
        whereArgs: normalizedIds,
      );
      return txn.delete(
        'messages',
        where: 'envelope_id IN ($placeholders)',
        whereArgs: normalizedIds,
      );
    });
  }

  Future<int> markCachedMessageFilesDeleted({
    required int deletedAtUnixMs,
  }) async {
    final db = _getDb();
    return db.update(
      'messages',
      {'attachment_deleted_at_unix_ms': deletedAtUnixMs},
      where:
          "((attachment_path LIKE '%Download/Envelope/received/%') OR "
          "(attachment_path LIKE '%Downloads/Envelope/received/%') OR "
          "text LIKE '%Download/Envelope/received/%' OR "
          "text LIKE '%Downloads/Envelope/received/%') AND "
          "(attachment_deleted_at_unix_ms IS NULL OR "
          'attachment_deleted_at_unix_ms <= 0)',
    );
  }

  // --- Chunked File Transfers ---

  Future<void> saveOutgoingFileTransfer({
    required String transferId,
    required String messageEnvelopeId,
    required String peerKeyId,
    required String peerDisplayName,
    required int createdAtUnixMs,
    required int messageCounter,
    required String filename,
    required String mime,
    required int totalSize,
    required int chunkSize,
    required int chunkCount,
    required String fileSha256,
    required String manifestEnvelopeId,
    required String manifestEnvelopeBase64,
    required String manifestJson,
    required List<Map<String, Object?>> chunks,
  }) async {
    final db = _getDb();
    await db.transaction((txn) async {
      await txn.insert('file_transfers', {
        'transfer_id': transferId,
        'message_envelope_id': messageEnvelopeId,
        'direction': 'outgoing',
        'peer_key_id': peerKeyId,
        'peer_display_name': peerDisplayName,
        'created_at_unix_ms': createdAtUnixMs,
        'message_counter': messageCounter,
        'filename': filename,
        'mime': mime,
        'total_size': totalSize,
        'chunk_size': chunkSize,
        'chunk_count': chunkCount,
        'file_sha256': fileSha256,
        'manifest_envelope_id': manifestEnvelopeId,
        'manifest_envelope_b64': manifestEnvelopeBase64,
        'manifest_json': manifestJson,
        'status': AndroidDeliveryStatus.created,
        'saved_path': null,
      }, conflictAlgorithm: ConflictAlgorithm.replace);
      for (final chunk in chunks) {
        await txn.insert('file_transfer_chunks', {
          'transfer_id': transferId,
          'chunk_index': chunk['chunk_index'],
          'chunk_sha256': chunk['chunk_sha256'],
          'chunk_size': chunk['chunk_size'],
          'envelope_id': chunk['envelope_id'],
          'envelope_b64': chunk['envelope_b64'],
          'chunk_data_b64': null,
        }, conflictAlgorithm: ConflictAlgorithm.replace);
      }
    });
  }

  Future<void> saveOutgoingFileTransferChunk({
    required String transferId,
    required int chunkIndex,
    required String chunkSha256,
    required int chunkSize,
    required String envelopeId,
    required String envelopeBase64,
  }) async {
    final db = _getDb();
    await db.insert('file_transfer_chunks', {
      'transfer_id': transferId,
      'chunk_index': chunkIndex,
      'chunk_sha256': chunkSha256,
      'chunk_size': chunkSize,
      'envelope_id': envelopeId,
      'envelope_b64': envelopeBase64,
      'chunk_data_b64': null,
    }, conflictAlgorithm: ConflictAlgorithm.replace);
  }

  Future<Map<String, Object?>?> getFileTransferByMessageEnvelopeId(
    String messageEnvelopeId,
  ) async {
    final db = _getDb();
    final maps = await db.query(
      'file_transfers',
      where: 'message_envelope_id = ?',
      whereArgs: [messageEnvelopeId],
      limit: 1,
    );
    if (maps.isEmpty) return null;
    return maps.first;
  }

  Future<Map<String, Object?>?> getFileTransfer(String transferId) async {
    final db = _getDb();
    final maps = await db.query(
      'file_transfers',
      where: 'transfer_id = ?',
      whereArgs: [transferId],
      limit: 1,
    );
    if (maps.isEmpty) return null;
    return maps.first;
  }

  Future<List<Map<String, Object?>>> getFileTransferChunks(
    String transferId,
  ) async {
    final db = _getDb();
    return db.query(
      'file_transfer_chunks',
      where: 'transfer_id = ?',
      whereArgs: [transferId],
      orderBy: 'chunk_index ASC',
    );
  }

  Future<void> upsertInboundFileManifest({
    required String transferId,
    required String messageEnvelopeId,
    required String peerKeyId,
    required String peerDisplayName,
    required int createdAtUnixMs,
    required int messageCounter,
    required String filename,
    required String mime,
    required int totalSize,
    required int chunkSize,
    required int chunkCount,
    required String fileSha256,
    required String manifestEnvelopeId,
    required String manifestEnvelopeBase64,
    required String manifestJson,
  }) async {
    final db = _getDb();
    await db.insert('file_transfers', {
      'transfer_id': transferId,
      'message_envelope_id': messageEnvelopeId,
      'direction': 'incoming',
      'peer_key_id': peerKeyId,
      'peer_display_name': peerDisplayName,
      'created_at_unix_ms': createdAtUnixMs,
      'message_counter': messageCounter,
      'filename': filename,
      'mime': mime,
      'total_size': totalSize,
      'chunk_size': chunkSize,
      'chunk_count': chunkCount,
      'file_sha256': fileSha256,
      'manifest_envelope_id': manifestEnvelopeId,
      'manifest_envelope_b64': manifestEnvelopeBase64,
      'manifest_json': manifestJson,
      'status': 'receiving',
      'saved_path': null,
    }, conflictAlgorithm: ConflictAlgorithm.replace);
  }

  Future<void> upsertInboundFileChunk({
    required String transferId,
    required int chunkIndex,
    required String chunkSha256,
    required int chunkSize,
    required String envelopeId,
    required String chunkDataBase64,
  }) async {
    final db = _getDb();
    await db.insert('file_transfer_chunks', {
      'transfer_id': transferId,
      'chunk_index': chunkIndex,
      'chunk_sha256': chunkSha256,
      'chunk_size': chunkSize,
      'envelope_id': envelopeId,
      'envelope_b64': null,
      'chunk_data_b64': chunkDataBase64,
    }, conflictAlgorithm: ConflictAlgorithm.replace);
  }

  Future<int> getReceivedFileChunkCount(String transferId) async {
    final db = _getDb();
    final maps = await db.query(
      'file_transfer_chunks',
      columns: ['COUNT(*) AS count'],
      where: 'transfer_id = ? AND chunk_data_b64 IS NOT NULL',
      whereArgs: [transferId],
    );
    final value = maps.first['count'];
    if (value is int) return value;
    return int.tryParse(value?.toString() ?? '') ?? 0;
  }

  Future<void> updateFileTransferStatus({
    required String transferId,
    required String status,
    String? savedPath,
  }) async {
    final db = _getDb();
    await db.update(
      'file_transfers',
      {'status': status, 'saved_path': savedPath},
      where: 'transfer_id = ?',
      whereArgs: [transferId],
    );
  }

  // --- Groups ---

  Future<List<AndroidGroupRecord>> getGroups() async {
    final db = _getDb();
    final maps = await db.query('groups', orderBy: _groupOrder);
    return maps.map((map) => AndroidGroupRecord.fromJson(map)).toList();
  }

  Future<AndroidGroupRecord?> getGroup(String groupId) async {
    final db = _getDb();
    final maps = await db.query(
      'groups',
      where: 'group_id = ?',
      whereArgs: [groupId],
      limit: 1,
    );
    if (maps.isEmpty) return null;
    return AndroidGroupRecord.fromJson(maps.first);
  }

  Future<void> upsertGroup(AndroidGroupRecord group) async {
    final db = _getDb();
    await db.insert(
      'groups',
      group.toJson(),
      conflictAlgorithm: ConflictAlgorithm.replace,
    );
  }

  Future<List<AndroidGroupMemberRecord>> getGroupMembers({
    String? groupId,
  }) async {
    final db = _getDb();
    final normalizedGroupId = groupId?.trim() ?? '';
    final maps = await db.query(
      'group_members',
      where: normalizedGroupId.isEmpty ? null : 'group_id = ?',
      whereArgs: normalizedGroupId.isEmpty ? null : [normalizedGroupId],
      orderBy: _groupMemberOrder,
    );
    return maps.map((map) => AndroidGroupMemberRecord.fromJson(map)).toList();
  }

  Future<AndroidGroupMemberRecord?> getGroupMember({
    required String groupId,
    required String keyId,
  }) async {
    final db = _getDb();
    final maps = await db.query(
      'group_members',
      where: 'group_id = ? AND key_id = ?',
      whereArgs: [groupId, keyId],
      limit: 1,
    );
    if (maps.isEmpty) return null;
    return AndroidGroupMemberRecord.fromJson(maps.first);
  }

  Future<void> upsertGroupMember(AndroidGroupMemberRecord member) async {
    final db = _getDb();
    await db.insert(
      'group_members',
      member.toJson(),
      conflictAlgorithm: ConflictAlgorithm.replace,
    );
  }

  Future<void> upsertGroupMembers(
    Iterable<AndroidGroupMemberRecord> members,
  ) async {
    final db = _getDb();
    await db.transaction((txn) async {
      for (final member in members) {
        await txn.insert(
          'group_members',
          member.toJson(),
          conflictAlgorithm: ConflictAlgorithm.replace,
        );
      }
    });
  }

  Future<void> addGroupEvent(AndroidGroupEventRecord event) async {
    final db = _getDb();
    await db.insert(
      'group_events',
      event.toJson(),
      conflictAlgorithm: ConflictAlgorithm.ignore,
    );
  }

  Future<List<AndroidGroupEventRecord>> getGroupEvents({
    required String groupId,
  }) async {
    final db = _getDb();
    final maps = await db.query(
      'group_events',
      where: 'group_id = ?',
      whereArgs: [groupId],
      orderBy: 'created_at_unix_ms ASC',
    );
    return maps.map(AndroidGroupEventRecord.fromJson).toList();
  }

  Future<List<AndroidGroupEventRecord>> getPortableGroupEvents() async {
    final db = _getDb();
    final maps = await db.query(
      'group_events',
      where: 'TRIM(event_type) <> ?',
      whereArgs: const ['group_message'],
      orderBy: 'group_id ASC, epoch ASC, created_at_unix_ms ASC, event_id ASC',
      limit: androidMaximumPortableGroupEvents + 1,
    );
    return androidNormalizePortableGroupEvents(
      maps.map(AndroidGroupEventRecord.fromJson),
    );
  }

  Future<void> createGroupWithMembers({
    required AndroidGroupRecord group,
    required List<AndroidGroupMemberRecord> members,
    required AndroidGroupEventRecord event,
  }) async {
    final db = _getDb();
    await db.transaction((txn) async {
      await txn.insert(
        'groups',
        group.toJson(),
        conflictAlgorithm: ConflictAlgorithm.replace,
      );
      for (final member in members) {
        await txn.insert(
          'group_members',
          member.toJson(),
          conflictAlgorithm: ConflictAlgorithm.replace,
        );
      }
      await txn.insert(
        'group_events',
        event.toJson(),
        conflictAlgorithm: ConflictAlgorithm.ignore,
      );
    });
  }

  static bool _departed(AndroidGroupMemberRecord member) =>
      member.status == AndroidGroupMemberStatus.removed ||
      member.status == AndroidGroupMemberStatus.left;

  Future<void> verifyGroupMember(
    AndroidGroupRecord group,
    AndroidGroupMemberRecord member, {
    bool trusted = true,
  }) async {
    if (member.groupId != group.groupId ||
        (!trusted && group.policy != AndroidGroupPolicy.verified) ||
        !group.isActive ||
        group.policy == AndroidGroupPolicy.consensus ||
        _departed(member) ||
        member.contactJson.trim().isEmpty) {
      throw StateError('请重新确认群组和成员。');
    }
    // A stale confirmation must never restore a removed member or confirm
    // a contact substituted while the fingerprint prompt was visible.
    final changed = await _getDb().update(
      'group_members',
      {
        'trust_state': trusted
            ? AndroidGroupTrustState.verified
            : AndroidGroupTrustState.unverified,
      },
      where: '''
        group_id = ? AND key_id = ? AND status = ? AND contact_json = ?
        AND joined_at_unix_ms IS ? AND trust_state = ?
        AND EXISTS (
          SELECT 1 FROM groups WHERE group_id = ? AND is_active = 1
          AND epoch = ? AND policy = ? AND owner_key_id = ?
          AND created_at_unix_ms = ?
        )
      ''',
      whereArgs: [
        group.groupId,
        member.keyId,
        member.status,
        member.contactJson,
        member.joinedAtUnixMs,
        member.trustState,
        group.groupId,
        group.epoch,
        group.policy,
        group.ownerKeyId,
        group.createdAtUnixMs,
      ],
    );
    if (changed != 1) throw StateError('成员已变化，请重新核对指纹。');
  }

  Future<void> updateGroupName({
    required String groupId,
    required String name,
  }) async {
    final db = _getDb();
    await db.update(
      'groups',
      {
        'name': name,
        'updated_at_unix_ms': DateTime.now().millisecondsSinceEpoch,
      },
      where: 'group_id = ?',
      whereArgs: [groupId],
    );
  }

  Future<void> deactivateGroup(String groupId) async {
    final db = _getDb();
    await db.update(
      'groups',
      {
        'is_active': 0,
        'updated_at_unix_ms': DateTime.now().millisecondsSinceEpoch,
      },
      where: 'group_id = ?',
      whereArgs: [groupId],
    );
  }

  // --- Sealed Envelopes ---

  Future<void> addSealedEnvelope(AndroidSealedEnvelopeRecord record) async {
    final db = _getDb();
    await db.insert(
      'sealed_envelopes',
      record.toJson(),
      conflictAlgorithm: ConflictAlgorithm.replace,
    );
  }

  Future<List<AndroidSealedEnvelopeRecord>> getSealedEnvelopes({
    int limit = _defaultSealHistoryLimit,
  }) async {
    final db = _getDb();
    final maps = await db.query(
      'sealed_envelopes',
      orderBy: _sealHistoryOrder,
      limit: limit,
    );
    return maps.map(AndroidSealedEnvelopeRecord.fromJson).toList();
  }

  Future<int> markSealedEnvelopeFilesDeleted({
    required int deletedAtUnixMs,
  }) async {
    final db = _getDb();
    return db.update(
      'sealed_envelopes',
      {'deleted_at_unix_ms': deletedAtUnixMs},
      where:
          "((uri IS NOT NULL AND uri != '') OR "
          "(display_path IS NOT NULL AND display_path != '') OR "
          "path != '') AND "
          "(deleted_at_unix_ms IS NULL OR deleted_at_unix_ms <= 0)",
    );
  }

  Future<void> clearInboundFileChunkData(String transferId) async {
    final db = _getDb();
    await db.update(
      'file_transfer_chunks',
      {'chunk_data_b64': null},
      where: 'transfer_id = ?',
      whereArgs: [transferId],
    );
  }

  Future<int> _countMessages({String? where, List<Object?>? whereArgs}) async {
    final db = _getDb();
    final maps = await db.query(
      'messages',
      columns: _messageCountColumns,
      where: where,
      whereArgs: whereArgs,
    );
    return _messageCount(maps.first['count']);
  }

  static int _messageCount(Object? value) {
    if (value is int) return value;
    return int.tryParse(value?.toString() ?? '') ?? 0;
  }

  // --- Metadata (Settings / Counters) ---

  Future<int> getNextMessageCounter() async {
    return (await getCounterLaneState()).nextMessageCounter;
  }

  Future<void> setNextMessageCounter(int counter) =>
      _getDb().transaction((txn) async {
        final lane = await _counterLaneInTransaction(txn);
        if (!androidHasValidCounterLane(
              nextMessageCounter: counter,
              counterNamespace: lane.counterNamespace,
              counterNamespaceBits: lane.counterNamespaceBits,
            ) ||
            counter < lane.nextMessageCounter) {
          throw ArgumentError.value(
            counter,
            'counter',
            'must advance the current namespaced counter lane',
          );
        }
        await _writeMetadata(txn, 'next_message_counter', counter.toString());
      });

  Future<int> reserveMessageCounter([int count = 1]) => _getDb().transaction((
    txn,
  ) async {
    final counter = (await _counterLaneInTransaction(txn)).nextMessageCounter;
    final next = androidAdvanceMessageCounter(counter, count);
    await _writeMetadata(txn, 'next_message_counter', next.toString());
    return counter;
  });

  Future<AndroidChatStore> getCounterLaneState() =>
      _getDb().transaction(_counterLaneInTransaction);

  Future<AndroidChatStore> _counterLaneInTransaction(Transaction txn) async {
    final metadata = await _readMetadata(txn, const {
      'next_message_counter',
      'counter_namespace',
      'counter_namespace_bits',
      'counter_device_id',
      'counter_retired_namespaces',
    });
    final nextCounter =
        int.tryParse(metadata['next_message_counter'] ?? '') ?? 1;
    final counterNamespace =
        int.tryParse(metadata['counter_namespace'] ?? '') ?? 0;
    final counterNamespaceBits =
        int.tryParse(metadata['counter_namespace_bits'] ?? '') ?? 0;
    final counterDeviceId = metadata['counter_device_id']?.trim() ?? '';
    final retired = _parseRetiredCounterNamespaces(
      metadata['counter_retired_namespaces'],
    );
    final current = AndroidChatStore.empty().copyWith(
      nextMessageCounter: nextCounter,
      counterNamespace: counterNamespace,
      counterNamespaceBits: counterNamespaceBits,
      counterDeviceId: counterDeviceId,
      retiredCounterNamespaces: retired.toList(),
    );
    if (current.hasValidCounterLane && counterDeviceId.isNotEmpty) {
      return current.normalized();
    }

    final excluded = androidCounterNamespacesToExclude([current]);
    final newNamespace = _randomCounterNamespace(excluded);
    final highWater = androidMessageCounterSequence(nextCounter);
    final nextSequence =
        highWater <=
            androidMaximumMessageCounterSequence -
                androidPortableRestoreCounterReservation
        ? (highWater + androidPortableRestoreCounterReservation)
              .clamp(1, androidMaximumMessageCounterSequence)
              .toInt()
        : 1;
    final migrated = current
        .copyWith(
          nextMessageCounter: androidComposeMessageCounter(
            nextSequence,
            newNamespace,
          ),
          counterNamespace: newNamespace,
          counterNamespaceBits: androidMessageCounterNamespaceBits,
          counterDeviceId: _randomCounterDeviceId(),
          retiredCounterNamespaces: excluded.toList(),
        )
        .normalized();
    await _writeCounterLaneMetadata(txn, migrated);
    return migrated;
  }

  Future<void> bindLegacyReceivedCountersToIdentity(
    String recipientIdentityKeyId,
  ) async {
    final recipientKeyId = recipientIdentityKeyId.trim();
    if (recipientKeyId.isEmpty) {
      throw ArgumentError.value(
        recipientIdentityKeyId,
        'recipientIdentityKeyId',
      );
    }
    final db = _getDb();
    await db.transaction((txn) async {
      await txn.execute(
        '''
        INSERT OR IGNORE INTO received_message_counters (
          recipient_identity_key_id,
          sender_key_id,
          message_counter,
          conversation_id,
          envelope_id,
          first_seen_at_unix_ms
        )
        SELECT
          ?,
          sender_key_id,
          message_counter,
          conversation_id,
          envelope_id,
          first_seen_at_unix_ms
        FROM received_message_counters
        WHERE recipient_identity_key_id = ''
      ''',
        [recipientKeyId],
      );
      await txn.delete(
        'received_message_counters',
        where: "recipient_identity_key_id = ''",
      );
    });
  }

  Future<List<AndroidReceivedCounterRanges>> getReceivedCounterRanges(
    String recipientIdentityKeyId,
  ) async {
    final recipientKeyId = recipientIdentityKeyId.trim();
    if (recipientKeyId.isEmpty) return const [];
    final db = _getDb();
    final rows = await db.query(
      'received_message_counters',
      columns: ['sender_key_id', 'message_counter'],
      where: 'recipient_identity_key_id = ?',
      whereArgs: [recipientKeyId],
      orderBy: 'sender_key_id ASC, message_counter ASC',
    );
    final counters = <AndroidReceivedCounterRanges>[];
    String? senderKeyId;
    var ranges = <AndroidReceivedCounterRange>[];
    int? start;
    int? end;

    void flushRange() {
      if (start != null && end != null) {
        ranges.add(AndroidReceivedCounterRange(start!, end!));
      }
      start = null;
      end = null;
    }

    void flushSender() {
      flushRange();
      if (senderKeyId != null && ranges.isNotEmpty) {
        counters.add(
          AndroidReceivedCounterRanges(
            senderKeyId: senderKeyId,
            ranges: List.unmodifiable(ranges),
          ),
        );
      }
      ranges = <AndroidReceivedCounterRange>[];
    }

    for (final row in rows) {
      final nextSender = row['sender_key_id']?.toString() ?? '';
      final nextCounter = row['message_counter'] as int?;
      if (nextSender.isEmpty || nextCounter == null || nextCounter <= 0) {
        continue;
      }
      if (senderKeyId != nextSender) {
        flushSender();
        senderKeyId = nextSender;
      }
      if (start == null) {
        start = nextCounter;
        end = nextCounter;
      } else if (end! < androidMaximumMessageCounter &&
          nextCounter == end! + 1) {
        end = nextCounter;
      } else if (nextCounter != end) {
        flushRange();
        start = nextCounter;
        end = nextCounter;
      }
    }
    flushSender();
    return androidNormalizeReceivedCounterRanges(counters);
  }

  Future<AndroidChatStore> exportLocalBackupStore({
    required String recipientIdentityKeyId,
    bool includeMessages = false,
  }) async {
    final recipientKeyId = recipientIdentityKeyId.trim();
    if (recipientKeyId.isEmpty) {
      throw ArgumentError.value(
        recipientIdentityKeyId,
        'recipientIdentityKeyId',
      );
    }
    await bindLegacyReceivedCountersToIdentity(recipientKeyId);
    final lane = await getCounterLaneState();
    return AndroidChatStore(
      contacts: await getContacts(),
      messages: includeMessages ? await getMessages() : const [],
      groups: await getGroups(),
      groupMembers: await getGroupMembers(),
      groupEvents: await getPortableGroupEvents(),
      nextMessageCounter: lane.nextMessageCounter,
      counterNamespace: lane.counterNamespace,
      counterNamespaceBits: lane.counterNamespaceBits,
      counterDeviceId: lane.counterDeviceId,
      receivedCounterRecipientKeyId: recipientKeyId,
      receivedCounterRanges: await getReceivedCounterRanges(recipientKeyId),
      retiredCounterNamespaces: lane.retiredCounterNamespaces,
    ).normalized();
  }

  Future<void> importLocalBackupStore(
    AndroidChatStore store, {
    required String recipientIdentityKeyId,
  }) async {
    final db = _getDb();
    final normalized = store.normalized();
    final recipientKeyId = recipientIdentityKeyId.trim();
    if (recipientKeyId.isEmpty ||
        normalized.receivedCounterRecipientKeyId?.trim() != recipientKeyId ||
        !normalized.hasValidCounterLane ||
        (normalized.counterDeviceId?.trim().isEmpty ?? true)) {
      throw const FormatException(
        'portable backup restore state is not bound to a fresh counter endpoint',
      );
    }
    await db.transaction((txn) async {
      final localMetadata = await _readMetadata(txn, const {
        'counter_namespace',
        'counter_retired_namespaces',
      });
      final retired = <int>{
        ..._parseRetiredCounterNamespaces(
          localMetadata['counter_retired_namespaces'],
        ),
        ...normalized.retiredCounterNamespaces,
      };
      final localNamespace =
          int.tryParse(localMetadata['counter_namespace'] ?? '') ?? 0;
      if (localNamespace > 0 &&
          localNamespace <= androidMessageCounterNamespaceMask &&
          localNamespace != normalized.counterNamespace) {
        retired.add(localNamespace);
      }
      await txn.delete('contacts');
      await txn.delete('messages');
      await txn.delete('pending_envelopes');
      await txn.delete('relay_ha_outbox');
      await txn.delete('relay_ha_result_outbox');
      await txn.delete('relay_ha_file_parts');
      await txn.delete('mailbox_quarantine');
      await txn.delete('deferred_mailbox_envelopes');
      await txn.delete('file_transfer_chunks');
      await txn.delete('file_transfers');
      await txn.delete('sealed_envelopes');
      await txn.delete('group_events');
      await txn.delete('group_members');
      await txn.delete('groups');
      await txn.delete('metadata');
      for (final contact in normalized.contacts) {
        await txn.insert(
          'contacts',
          contact.toJson(),
          conflictAlgorithm: ConflictAlgorithm.replace,
        );
      }
      for (final group in normalized.groups) {
        await txn.insert(
          'groups',
          group.toJson(),
          conflictAlgorithm: ConflictAlgorithm.replace,
        );
      }
      for (final member in normalized.groupMembers) {
        await txn.insert(
          'group_members',
          member.toJson(),
          conflictAlgorithm: ConflictAlgorithm.replace,
        );
      }
      for (final event in normalized.groupEvents) {
        await txn.insert(
          'group_events',
          event.toJson(),
          conflictAlgorithm: ConflictAlgorithm.ignore,
        );
      }
      for (final message in normalized.messages) {
        await txn.insert(
          'messages',
          (message.isOutgoing &&
                      message.deliveryStatus == AndroidDeliveryStatus.sent
                  ? message.copyWith(
                      deliveryStatus: AndroidDeliveryStatus.legacySent,
                    )
                  : message)
              .toJson(),
          conflictAlgorithm: ConflictAlgorithm.replace,
        );
      }
      await _writeCounterLaneMetadata(
        txn,
        normalized.copyWith(retiredCounterNamespaces: retired.toList()),
      );
      await _insertReceivedCounterRanges(
        txn,
        recipientKeyId,
        normalized.receivedCounterRanges,
      );
    });
  }

  Future<Map<String, String>> _readMetadata(
    DatabaseExecutor db,
    Set<String> keys,
  ) async {
    if (keys.isEmpty) return const {};
    final ordered = keys.toList();
    final rows = await db.query(
      'metadata',
      columns: ['key', 'value'],
      where: _metadataKeysWhere(ordered.length),
      whereArgs: ordered,
    );
    return _metadataValues(rows);
  }

  static String _metadataKeysWhere(int count) =>
      'key IN (${List.filled(count, '?').join(',')})';

  static Map<String, String> _metadataValues(List<Map<String, Object?>> rows) {
    return {
      for (final row in rows)
        if (row['key'] != null && row['value'] != null)
          row['key'].toString(): row['value'].toString(),
    };
  }

  Future<void> _writeMetadata(
    DatabaseExecutor db,
    String key,
    String value, {
    Batch? batch,
  }) async {
    final values = {'key': key, 'value': value};
    if (batch != null) {
      batch.insert(
        'metadata',
        values,
        conflictAlgorithm: ConflictAlgorithm.replace,
      );
    } else {
      await db.insert(
        'metadata',
        values,
        conflictAlgorithm: ConflictAlgorithm.replace,
      );
    }
  }

  Future<void> _writeCounterLaneMetadata(
    DatabaseExecutor db,
    AndroidChatStore lane,
  ) async {
    if (!lane.hasValidCounterLane ||
        (lane.counterDeviceId?.trim().isEmpty ?? true)) {
      throw const FormatException('counter lane metadata is invalid');
    }
    await _writeMetadata(
      db,
      'next_message_counter',
      lane.nextMessageCounter.toString(),
    );
    await _writeMetadata(
      db,
      'counter_namespace',
      lane.counterNamespace.toString(),
    );
    await _writeMetadata(
      db,
      'counter_namespace_bits',
      lane.counterNamespaceBits.toString(),
    );
    await _writeMetadata(db, 'counter_device_id', lane.counterDeviceId!.trim());
    await _writeMetadata(
      db,
      'counter_retired_namespaces',
      jsonEncode(lane.retiredCounterNamespaces),
    );
  }

  Set<int> _parseRetiredCounterNamespaces(String? json) {
    if (json == null || json.trim().isEmpty) return <int>{};
    try {
      final decoded = jsonDecode(json);
      if (decoded is! List) return <int>{};
      return decoded
          .whereType<num>()
          .map((value) => value.toInt())
          .where(
            (value) => value > 0 && value <= androidMessageCounterNamespaceMask,
          )
          .toSet();
    } catch (_) {
      return <int>{};
    }
  }

  int _randomCounterNamespace(Set<int> excluded) {
    final random = Random.secure();
    int value;
    do {
      value = (random.nextInt(1 << 16) << 16) | random.nextInt(1 << 16);
    } while (value == 0 || excluded.contains(value));
    return value;
  }

  String _randomCounterDeviceId() {
    final random = Random.secure();
    final suffix = List.generate(
      16,
      (_) => random.nextInt(256).toRadixString(16).padLeft(2, '0'),
    ).join();
    return 'android-$suffix';
  }

  Future<void> _insertReceivedCounterRanges(
    DatabaseExecutor db,
    String recipientIdentityKeyId,
    List<AndroidReceivedCounterRanges> counters,
  ) async {
    final normalized = androidNormalizeReceivedCounterRanges(counters);
    final firstSeenAt = DateTime.now().millisecondsSinceEpoch;
    var batch = db.batch();
    var batchCount = 0;
    for (final sender in normalized) {
      for (final range in sender.ranges) {
        for (var counter = range.start; ; counter += 1) {
          batch.insert(
            'received_message_counters',
            {
              'recipient_identity_key_id': recipientIdentityKeyId,
              'sender_key_id': sender.senderKeyId,
              'message_counter': counter,
              'conversation_id': sender.senderKeyId,
              'envelope_id':
                  'portable-backup:$recipientIdentityKeyId:${sender.senderKeyId}:$counter',
              'first_seen_at_unix_ms': firstSeenAt,
            },
            conflictAlgorithm: ConflictAlgorithm.ignore,
          );
          batchCount += 1;
          if (batchCount == 1000) {
            await batch.commit(noResult: true);
            batch = db.batch();
            batchCount = 0;
          }
          if (counter == range.end) break;
        }
      }
    }
    if (batchCount > 0) await batch.commit(noResult: true);
  }

  // --- Clean Store ---

  Future<void> clearAll() async {
    final db = _getDb();
    await db.transaction((txn) async {
      final counterMetadata = await _readMetadata(txn, const {
        'counter_namespace',
        'counter_retired_namespaces',
      });
      final retired = _parseRetiredCounterNamespaces(
        counterMetadata['counter_retired_namespaces'],
      );
      final activeNamespace =
          int.tryParse(counterMetadata['counter_namespace'] ?? '') ?? 0;
      if (activeNamespace > 0 &&
          activeNamespace <= androidMessageCounterNamespaceMask) {
        retired.add(activeNamespace);
      }
      await txn.delete('contacts');
      await txn.delete('messages');
      await txn.delete('pending_envelopes');
      await txn.delete('relay_ha_outbox');
      await txn.delete('relay_ha_result_outbox');
      await txn.delete('relay_ha_file_parts');
      await txn.delete('mailbox_quarantine');
      await txn.delete('deferred_mailbox_envelopes');
      await txn.delete('file_transfer_chunks');
      await txn.delete('file_transfers');
      await txn.delete('sealed_envelopes');
      await txn.delete('group_events');
      await txn.delete('group_members');
      await txn.delete('groups');
      await txn.delete('metadata');
      if (retired.isNotEmpty) {
        await _writeMetadata(
          txn,
          'counter_retired_namespaces',
          jsonEncode(retired.toList()..sort()),
        );
      }
    });
  }

  // --- Migration ---

  Future<void> migrateFromOldStore(String oldStoreJson) async {
    if (oldStoreJson.trim().isEmpty) return;
    try {
      final oldStore = AndroidChatStore.fromJsonString(oldStoreJson);
      final db = _getDb();
      await db.transaction((txn) async {
        for (final contact in oldStore.contacts) {
          await txn.insert(
            'contacts',
            contact.toJson(),
            conflictAlgorithm: ConflictAlgorithm.replace,
          );
        }
        for (final message in oldStore.messages) {
          await txn.insert(
            'messages',
            (message.isOutgoing &&
                        message.deliveryStatus == AndroidDeliveryStatus.sent
                    ? message.copyWith(
                        deliveryStatus: AndroidDeliveryStatus.legacySent,
                      )
                    : message)
                .toJson(),
            conflictAlgorithm: ConflictAlgorithm.replace,
          );
        }
        await _backfillReceivedMessageCounters(txn);
        await txn.insert('metadata', {
          'key': 'next_message_counter',
          'value': oldStore.nextMessageCounter.toString(),
        }, conflictAlgorithm: ConflictAlgorithm.replace);
      });
    } catch (_) {
      // If parsing or database insertion fails, we let it throw or handle it
      rethrow;
    }
  }
}

class AndroidPendingEnvelopeRecord {
  const AndroidPendingEnvelopeRecord({
    required this.envelopeId,
    required this.logicalMessageId,
    this.logicalKind = AndroidPendingEnvelopeKind.message,
    required this.recipientKeyId,
    required this.recipientDisplayName,
    required this.recipientContactJson,
    required this.envelopeBase64,
    required this.createdAtUnixMs,
    required this.childIndex,
    required this.childCount,
    this.attemptCount = 0,
    this.nextAttemptAtUnixMs,
    this.lastError,
    this.deliveryStatus = AndroidDeliveryStatus.pending,
    this.lastRoute,
  });

  factory AndroidPendingEnvelopeRecord.fromJson(Map<Object?, Object?> json) {
    return AndroidPendingEnvelopeRecord(
      envelopeId: json['envelope_id']?.toString() ?? '',
      logicalMessageId: json['logical_message_id']?.toString() ?? '',
      logicalKind:
          json['logical_kind']?.toString() ??
          AndroidPendingEnvelopeKind.message,
      recipientKeyId: json['recipient_key_id']?.toString() ?? '',
      recipientDisplayName: json['recipient_display_name']?.toString() ?? '',
      recipientContactJson: json['recipient_contact_json']?.toString() ?? '',
      envelopeBase64: json['envelope_b64']?.toString() ?? '',
      createdAtUnixMs: (json['created_at_unix_ms'] as num?)?.toInt() ?? 0,
      childIndex: (json['child_index'] as num?)?.toInt() ?? 0,
      childCount: (json['child_count'] as num?)?.toInt() ?? 1,
      attemptCount: (json['attempt_count'] as num?)?.toInt() ?? 0,
      nextAttemptAtUnixMs: (json['next_attempt_at_unix_ms'] as num?)?.toInt(),
      lastError: json['last_error']?.toString(),
      deliveryStatus:
          json['delivery_status']?.toString() ?? AndroidDeliveryStatus.pending,
      lastRoute: json['last_route']?.toString(),
    );
  }

  final String envelopeId;
  final String logicalMessageId;
  final String logicalKind;
  final String recipientKeyId;
  final String recipientDisplayName;
  final String recipientContactJson;
  final String envelopeBase64;
  final int createdAtUnixMs;
  final int childIndex;
  final int childCount;
  final int attemptCount;
  final int? nextAttemptAtUnixMs;
  final String? lastError;
  final String deliveryStatus;
  final String? lastRoute;

  AndroidContactRecord toContactRecord() => AndroidContactRecord(
    keyId: recipientKeyId,
    displayName: recipientDisplayName,
    contactJson: recipientContactJson,
  );

  Map<String, Object?> toJson() => {
    'envelope_id': envelopeId,
    'logical_message_id': logicalMessageId,
    'logical_kind': logicalKind,
    'recipient_key_id': recipientKeyId,
    'recipient_display_name': recipientDisplayName,
    'recipient_contact_json': recipientContactJson,
    'envelope_b64': envelopeBase64,
    'created_at_unix_ms': createdAtUnixMs,
    'child_index': childIndex,
    'child_count': childCount,
    'attempt_count': attemptCount,
    'next_attempt_at_unix_ms': nextAttemptAtUnixMs,
    'last_error': lastError,
    'delivery_status': deliveryStatus,
    'last_route': lastRoute,
  };
}

abstract final class AndroidPendingEnvelopeKind {
  static const message = 'message';
  static const groupControl = 'group_control';
}

class AndroidSealedEnvelopeRecord {
  const AndroidSealedEnvelopeRecord({
    required this.envelopeId,
    required this.kind,
    required this.recipientKeyId,
    required this.recipientDisplayName,
    required this.createdAtUnixMs,
    required this.messageCounter,
    this.sourceName,
    required this.payloadSize,
    required this.envelopeSize,
    required this.path,
    this.uri,
    this.displayPath,
    this.mime,
    this.sizeBytes,
    this.deletedAtUnixMs,
  });

  final String envelopeId;
  final String kind;
  final String recipientKeyId;
  final String recipientDisplayName;
  final int createdAtUnixMs;
  final int messageCounter;
  final String? sourceName;
  final int payloadSize;
  final int envelopeSize;
  final String path;
  final String? uri;
  final String? displayPath;
  final String? mime;
  final int? sizeBytes;
  final int? deletedAtUnixMs;

  bool get isFile => kind == 'file' || kind == 'group_file';
  bool get isDeleted => (deletedAtUnixMs ?? 0) > 0;

  String get displayPathOrPath {
    final display = displayPath?.trim() ?? '';
    if (display.isNotEmpty) return display;
    return path;
  }

  String get locationPath {
    final display = displayPathOrPath.trim();
    if (display.isNotEmpty) return display;
    return uri?.trim() ?? '';
  }

  Map<String, Object?> toJson() => {
    'envelope_id': envelopeId,
    'kind': kind,
    'recipient_key_id': recipientKeyId,
    'recipient_display_name': recipientDisplayName,
    'created_at_unix_ms': createdAtUnixMs,
    'message_counter': messageCounter,
    'source_name': sourceName,
    'payload_size': payloadSize,
    'envelope_size': envelopeSize,
    'path': path,
    'uri': uri,
    'display_path': displayPath,
    'mime': mime,
    'size_bytes': sizeBytes,
    'deleted_at_unix_ms': deletedAtUnixMs,
  };

  static AndroidSealedEnvelopeRecord fromJson(Map<String, Object?> json) {
    return AndroidSealedEnvelopeRecord(
      envelopeId: json['envelope_id']?.toString() ?? '',
      kind: json['kind']?.toString() ?? 'text',
      recipientKeyId: json['recipient_key_id']?.toString() ?? '',
      recipientDisplayName: json['recipient_display_name']?.toString() ?? '',
      createdAtUnixMs: (json['created_at_unix_ms'] as num?)?.toInt() ?? 0,
      messageCounter: (json['message_counter'] as num?)?.toInt() ?? 0,
      sourceName: json['source_name']?.toString(),
      payloadSize: (json['payload_size'] as num?)?.toInt() ?? 0,
      envelopeSize: (json['envelope_size'] as num?)?.toInt() ?? 0,
      path: json['path']?.toString() ?? '',
      uri: json['uri']?.toString(),
      displayPath: json['display_path']?.toString(),
      mime: json['mime']?.toString(),
      sizeBytes: (json['size_bytes'] as num?)?.toInt(),
      deletedAtUnixMs: (json['deleted_at_unix_ms'] as num?)?.toInt(),
    );
  }
}
