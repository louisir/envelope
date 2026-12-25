part of 'main.dart';

// This file is injected into the private work copy only. No external Intent,
// shared storage, launcher, clipboard or remote command channel is used.
class _Net01 {
  _Net01(this.page);
  final _EnvelopeHomePageState page;
  static const channel = MethodChannel('net01');
  static late File log;
  static final tiles = <BuildContext, AndroidMessageRecord>{};
  static final surface = GlobalKey();
  static void tile(BuildContext context,AndroidMessageRecord msg) => tiles[context]=msg;
  static String digest(String text) => crypto.sha256.convert(utf8.encode(text)).toString();
  static void emit(Map<String,dynamic> data) {
    log.writeAsStringSync('${jsonEncode(data)}\n',mode: FileMode.append,flush:true);
  }
  static void stage(Map<String,Object?> row) {
    emit({'staged':AndroidRelayHaAdapter.binding(row),'logical':row['logical_message_id']});
  }
  static void need(bool ok,String step) { if(!ok) throw StateError(step); }
  late Map<String,dynamic> cfg;
  late Directory folder;
  late String name, op, flow, self, peer;
  late AndroidDbStore db;
  String step='start';
  final failed=<ServerSocket>[];
  final http=HttpClient(context: SecurityContext(withTrustedRoots:false));
  static const allowed={'192.168.30.26','192.168.20.38','192.168.20.41','192.168.30.27'};
  Future<void> run() async {
    final path=(await channel.invokeMethod<String>('dir'))!;
    need(path.endsWith('/com.iamlouis.envelope.net01/files'),'package');
    final request=File('$path/next');
    cfg=jsonDecode(await request.readAsString()) as Map<String,dynamic>;
    final session=cfg['session'] as String;
    final id=RegExp(r'^[a-f0-9]{32}$');
    need(id.hasMatch(session),'session');
    folder=Directory('$path/$session');
    need(!folder.existsSync(),'used session');
    folder.createSync();
    final member=cfg.remove('member');
    if(member!=null)request.writeAsStringSync(jsonEncode(cfg),flush:true);
    request.renameSync('${folder.path}/input');
    log=File('${folder.path}/events');
    try {
      op=cfg['mode']; name=cfg['name'];
      need(id.hasMatch(name),'vault');
      step='vault';
      final vault=File('$path/$name.vault');
      final native=page._nativeCore;
      if(op=='init'||member!=null){
        need(!vault.existsSync(),'fresh');
        final user=member==null?native.recoverIdentity(displayName:'Net01',
          recoveryPhrase:native.generateRecoveryPhrase()).identityJson:jsonEncode(member['device_identity']);
        final password=base64Url.encode(List<int>.generate(32,(_)=>Random.secure().nextInt(256)));
        final sealed=(await channel.invokeMethod<Uint8List>('seal',Uint8List.fromList(utf8.encode(jsonEncode(
          {'password':password,'identity':user,'member':member})))) )!;
        vault.createSync(exclusive:true);
        vault.writeAsBytesSync(sealed,flush:true);
      }
      final secrets=jsonDecode(utf8.decode((await channel.invokeMethod<Uint8List>('open',vault.readAsBytesSync()))!));
      final identity=secrets['identity'] as String;
      final contact=native.contactFromIdentityJson(identity);
      final key=jsonDecode(contact)['key_id'] as String;
      final me=SecureIdentityRecord(identityJson:identity,keyId:key,displayName:'Net01');
      page._secureIdentity=me;
      page._secureIdentityReady=true;
      AndroidDbStore.labName=name;
      db=AndroidDbStore.instance;
      step='sqlcipher';
      await db.ensureOpen(() async=>secrets['password'] as String);
      if(op=='init'){
        need((await db.getMessages()).isEmpty && (await db.getChatDirectory()).contacts.isEmpty,'dirty');
        emit({'KeyId':key,'DeviceId':page._androidDeviceIdFor(me),'contact':contact,'empty':true});
        if(cfg['fixture']==true){
          step='offline fixture';
          final other=native.recoverIdentity(displayName:'Probe',recoveryPhrase:native.generateRecoveryPhrase());
          final peer=native.parseContact(native.contactFromIdentityJson(other.identityJson));
          final record=AndroidContactRecord(keyId:peer.keyId,displayName:peer.displayName,
            contactJson:peer.contactJson,deviceId:'probe');
          await db.upsertContact(record);
          await db.addMessage(AndroidMessageRecord(envelopeId:name,conversationId:peer.keyId,
            direction:'incoming',peerKeyId:peer.keyId,peerDisplayName:peer.displayName,
            createdAtUnixMs:DateTime.now().millisecondsSinceEpoch,messageCounter:1,
            text:'fixture-$name',opaqueEnvelopeBase64:''),recipientIdentityKeyId:key);
          page._openAndroidChat(record);
          await page._refreshAndroidChatStore();
          await render();
        }
      } else {
        await execute(secrets['member'],member!=null);
      }
      await page._androidP2p.stop();
      await db.close();
      emit({'complete':true});
    } catch(e,stack) {
      emit({'error':e.runtimeType.toString(),'step':step,'code':e is RelayHaException?e.code:null,
        'reason':e is RelayHaException?e.reasonCode:null,'stack':stack.toString().split('\n').take(7).toList()});
    } finally {
      for(final gate in failed) {await gate.close();}
      http.close(force:true);
      await channel.invokeMethod('done');
    }
  }

  Future<Map<String,Object?>> transport(Uri endpoint,String method,String path,Map<String,Object?>? body) async {
    need(endpoint.host=='127.0.0.1' && endpoint.scheme=='https' && path.startsWith('v2/'),'origin');
    if (endpoint.port!=1) throw const RelayHaException('TRANSPORT_ERROR');
    String? destination;
    if(cfg['primary']!=null && body?['body_b64'] is String){
      final data=jsonDecode(utf8.decode(base64Url.decode(base64Url.normalize(body!['body_b64'] as String))));
      destination=(data['binding']?['recipient_key_id']??data['owner_key_id']) as String?;
    }
    if(flow=='recovery' && op=='send' && path=='v2/envelopes' && destination==cfg['primary']){
      emit({'blocked':'/$path','target':destination});
      throw const RelayHaException('TRANSPORT_ERROR');
    }
    final base=Uri.parse(cfg['url'] as String);
    final uri=base.resolve(path);
    need(uri.host=='192.168.30.26' && uri.scheme=='https' && uri.port>=1024 && uri.path.startsWith('/v2/'),'pin');
    final request=await http.openUrl(method,uri);
    request.followRedirects=false;
    if(body!=null) AndroidRelayHaClient.writeJsonBody(request,body);
    final response=await request.close();
    final text=await utf8.decoder.bind(response).join();
    emit({'http':uri.path,'status':response.statusCode,'sha256':digest(text),'target':destination});
    final json=(jsonDecode(text) as Map).cast<String,Object?>();
    if(response.statusCode<200 || response.statusCode>=300){
      throw RelayHaException(json['code']?.toString()??'HTTP_ERROR',
        reasonCode:(json['reason_code']??json['reason'])?.toString());
    }
    return json;
  }

  Future<String> command(int i) async {
    final f=File('${folder.path}/cmd$i');
    final timer=Stopwatch()..start();
    while(!f.existsSync()){
      need(timer.elapsed.inSeconds<76,'expired command');
      await Future<void>.delayed(const Duration(milliseconds:70));
    }
    return f.renameSync('${f.path}.used').readAsStringSync().trim();
  }

  String ticket(String device,String ip,int port){
    final now=DateTime.now().millisecondsSinceEpoch;
    return AndroidP2pTicket(deviceId:device,addrs:[ip],port:port,createdAtUnixMs:now,expiresAtUnixMs:now+600000).encode();
  }

  Future<int> reject(String via) async {
    final gate=await ServerSocket.bind(self,0);
    failed.add(gate);
    gate.listen((socket) async {
      try{
        if(socket.remoteAddress.address!=peer) return;
        final data=BytesBuilder();
        await for(final piece in socket.timeout(const Duration(seconds:5))){
          data.add(piece);
          need(data.length<65536,'frame');
          if(data.length>=4){
            final raw=data.toBytes();
            final size=ByteData.sublistView(raw).getUint32(0);
            if(data.length==size+4){
              wire(via,raw.sublist(4),'failed');
              break;
            }
          }
        }
      } finally {socket.destroy();}
    });
    return gate.port;
  }

  void wire(String via, Uint8List bytes, String result) {
    emit({'wire':{'via':via,'hash':base64Url.encode(crypto.sha256.convert(bytes).bytes).replaceAll('=',''),'result':result}});
  }

  Future<void> execute(dynamic participant,bool fresh) async {
    step='config';
    flow=cfg['case']; self=cfg['self']; peer=cfg['peer'];
    need(allowed.contains(self)&&allowed.contains(peer)&&self!=peer,'peer');
    need((cfg['cluster'] as String).startsWith('lab-tcp-'),'cluster');
    http.findProxy=(_)=>'DIRECT';
    http.badCertificateCallback=(cert,host,port)=>host=='192.168.30.26' &&
      crypto.sha256.convert(cert.der).toString().toUpperCase()==cfg['pin'];
    final relay=AndroidRelayHaClient(adminPublic:cfg['admin'],clusterId:cfg['cluster'],
      bootstrapUrls:['https://127.0.0.1:1/'],native:page._nativeCore.haV2,store:db.relayHa,transport:transport);
    page._androidRelayClient=Future.value(relay);
    AndroidP2pTransport.labBind=self;
    AndroidP2pTransport.labPeer=peer;
    AndroidP2pTransport.labDrop=(data,ack){
      emit({'ack':ack.toJson()});
      wire(flow=='route'?'route':'direct',data,flow=='ackloss'?'ack_lost':'returned');
      return flow=='ackloss';
    };
    if(participant!=null){
      await multi(participant as Map<String,dynamic>,fresh);
      relay.close();
      return;
    }
    final parsed=page._nativeCore.parseContact(cfg['contact']);
    final device=cfg['device'] as String;
    final record=AndroidContactRecord(keyId:parsed.keyId,displayName:parsed.displayName,
      contactJson:parsed.contactJson,deviceId:device,
      p2pTicket:op=='send'?ticket(device,peer,cfg['direct']):null);
    if(op=='listen'||op=='send'){
      need((await db.getChatDirectory()).contacts.isEmpty && (await db.getMessages()).isEmpty,'unused');
      await db.upsertContact(record);
    }
    need((await db.getChatDirectory()).contacts.single.keyId==record.keyId,'peer mismatch');
    page._openAndroidChat(record);
    await page._refreshAndroidChatStore();
    if(op=='check'){
      step='check';
      emit({'check':await snapshot()});
      if(cfg['render']==true)await render();
      return;
    }
    if(op=='listen'){
      step='listen';
      final status=await page._ensureAndroidP2pListening(syncServerEndpoint:false);
      final direct=['direct','ackloss'].contains(flow)?status.port:await reject('direct');
      final route=flow=='route'?status.port:await reject('route');
      if(flow!='direct'){
        step='publish';
        await page._publishAndroidServerEndpoint(p2pStatus:AndroidP2pStatus(listening:true,
          ticket:ticket(page._androidDeviceIdFor(page._requireAndroidIdentity()),self,route),
          addrs:[self],port:route,expiresAtUnixMs:DateTime.now().millisecondsSinceEpoch+600000),force:true);
      }
      emit({'listening':direct,'route':route,'empty':true});
      for(var i=0;i<2;i++){
        final cmd=await command(i);
        if(cmd=='stop')break;
        need(cmd=='pull','target operation');
        step='pull';
        final sync=await page._pullAndroidServerMailbox(automatic:true);
        emit({'sync':{'Pulled':sync['pulled'],'Imported':sync['imported'],'Duplicates':sync['duplicates'],
          'Quarantined':sync['quarantined'],'Acknowledged':sync['acked']},'after':await snapshot()});
      }
      emit({'end':await snapshot()});
    } else {
      if(op=='send'){
        step='send';
        need(cfg['text']=='D1-$name','text');
        await page._sendAndroidP2pText(text:cfg['text'],recipientKeyId:record.keyId);
      } else {
        step='resume';
        final prior=await snapshot();
        need(op=='resume' && prior['id']==cfg['original'] && prior['retained']==true &&
            prior['pending']=='Pending' && prior['verified']==false,'original');
        emit({'reopened':prior});
        final pending=(await db.relayHa.pendingOutgoing()).single;
        final retry=await db.relayHa.outgoingRetry(pending);
        final due=(retry?['next_attempt_at'] as int?)??0;
        final delay=due-DateTime.now().millisecondsSinceEpoch+200;
        need(delay<35000,'retry delay');
        if(delay>0)await Future<void>.delayed(Duration(milliseconds:delay));
        await page._reconcileAndroidRelayOutbox();
      }
      emit({'end':await snapshot()});
      if(await command(0)=='poll'){
        step='result';
        await page._reconcileAndroidRelayOutbox();
        emit({'final':await snapshot()});
      }
    }
    relay.close();
  }

  Future<Map<String,dynamic>> snapshot() async {
    final msg=(await db.getMessages()).single;
    final peer=(await db.getChatDirectory()).contacts.single;
    final key=page._requireAndroidIdentity().keyId;
    final outgoing=msg.isOutgoing;
    final row=outgoing?await db.relayHa.outgoing(senderKeyId:key,recipientKeyId:peer.keyId,envelopeId:msg.envelopeId):
        await db.relayHa.incomingResult(senderKeyId:peer.keyId,recipientKeyId:key,envelopeId:msg.envelopeId);
    need(row!=null && peer.keyId==msg.peerKeyId,'binding');
    final result=row!['result_evidence_json'] as String?;
    final ack=row['signed_result_json'] as String?;
    final binding=outgoing?AndroidRelayHaAdapter.binding(row):null;
    final verified=result!=null && page._nativeCore.haV2({'op':'verify_result','contact':jsonDecode(peer.contactJson),
      'binding':binding,'result':jsonDecode(result)})['outcome']=='delivered';
    return {'count':1,'id':msg.envelopeId,'peer':peer.keyId,'self':key,'body':digest(msg.text),
      'direction':outgoing?'Outgoing':'Incoming','hidden':false,
      'pending':row['delivery_state']=='pending'?'Pending':row['delivery_state'],
      'delivery':verified?'Delivered':row['delivery_state'],
      'storage':const {'replicated':'Replicated','local_pending':'LocalPending'}[row['storage_state']],
      'binding':binding,'retained':(row['envelope_b64'] as String? ?? '').isNotEmpty,
      'verified':verified,'result':result,'ack':ack,'ackId':outgoing?null:row['envelope_id'],
      'ackHash':outgoing?null:row['envelope_sha256'],'outcome':row['outcome']=='delivered'?'Delivered':row['outcome']};
  }

  Future<void> render() async {
    step='render';
    final msg=(await db.getMessages()).single;
    final frames=await channel.invokeMethod<int>('frames')??0;
    final boundary=surface.currentContext!.findRenderObject() as RenderRepaintBoundary;
    bool showsText(BuildContext element) {
      var found=false;
      void inspect(Element child){
        if(child is RenderObjectElement && child.renderObject is RenderEditable){
          final p=child.renderObject as RenderEditable;
          if(p.attached && p.hasSize && !p.size.isEmpty && p.text?.toPlainText()==msg.text &&
            privateLabTileInViewport(child)) found=true;
        }
        child.visitChildElements(inspect);
      }
      element.visitChildElements(inspect);
      return found;
    }
    for(var i=0;i<8;i++){
      boundary.markNeedsPaint();
      WidgetsBinding.instance.scheduleForcedFrame();
      await WidgetsBinding.instance.endOfFrame.timeout(const Duration(seconds:2));
      await Future<void>.delayed(const Duration(milliseconds:80));
      final visible=tiles.entries.where((e)=>e.key.mounted && e.value.envelopeId==msg.envelopeId &&
        e.value.text==msg.text && privateLabTileInViewport(e.key) && showsText(e.key)).length;
      final painted=await channel.invokeMethod<int>('frames')??0;
      if(i==0 || i==7) emit({'view':WidgetsBinding.instance.lifecycleState?.name,
        'tiles':tiles.length,'messages':page._androidChatStore.messages.length,
        'visible':tiles.keys.where(privateLabTileInViewport).length,'text':visible,
        'initial':frames,'painted':painted,'width':boundary.size.width,'height':boundary.size.height,
        'boxes':tiles.keys.where((c)=>c.mounted).map((c){
          final box=c.findRenderObject() as RenderBox;
          final pos=box.localToGlobal(Offset.zero);
          return [ModalRoute.of(c)?.isCurrent,box.size.width,box.size.height,pos.dx,pos.dy];
        }).toList()});
      if(visible==1){
        final image=await boundary.toImage(pixelRatio:2);
        final bytes=(await image.toByteData(format:netImage.ImageByteFormat.rawRgba))!;
        image.dispose();
        final pixels=bytes.buffer.asUint32List();
        need(pixels.length==720*1280 && pixels.any((v)=>v!=pixels.first),'blank surface');
        emit({'offscreen':visible,'total':(await db.getMessages()).length,'frames':painted,
          'rgba_sha256':crypto.sha256.convert(bytes.buffer.asUint8List()).toString(),
          'id':msg.envelopeId,'body':digest(msg.text)});
        return;
      }
    }
    throw StateError('not visible');
  }
}
