    if ((op as String).startsWith('intro')) {
      Future<List<String>> keys() async =>
        (await db.getChatDirectory()).contacts.map((c)=>c.keyId).toList()..sort();
      r['before']=await keys();
      if(op=='introPublish') {
        final bundle=await page._createAndroidIntroBundle(ttlSeconds:q['ttl'] as int);
        final session=page._newServerSessionId();
        final api=page._createEnvelopeServerClient();
        try {
          final result=await api.publishIntroSession(sessionId:session,ownerBundleJson:bundle.bundleJson);
          _Net01.need(result.ownerKeyId==me.keyId && result.sessionId==session,'publisher');
          r['payload']=page._encodeAndroidIntroQrPayload(bundleJson:bundle.bundleJson,
              sessionId:session,serverUrl:api.activeBaseUri.toString());
          r['expires']=bundle.expiresAtUnixMs;
          r['session']=session;
        } finally {api.close();}
      } else if(op!='introState'){
        final decoded=page._decodeAndroidIntroQrPayload(q['payload'] as String);
        final session=decoded.sessionId!;
        _Net01.need(decoded.serverUrl=='https://127.0.0.1:1/' && session==q['session'],'lab service');
        if(op=='introPoll'){
          final client=page._createEnvelopeServerClient(decoded.serverUrl);
          try {
            final answer=await client.pollIntroSessionResponse(sessionId:session);
            _Net01.need(answer.sessionId==session && answer.ownerKeyId==me.keyId,'lookup');
            if(answer.hasResponderBundle){
              final res=page._nativeCore.verifyIntroBundle(answer.responderBundleJson!);
              _Net01.need(res.keyId==targets.single.keyId,'response');
              await page._saveAndroidIntroBundle(res);
              r['peer']=res.keyId;
            }
          } finally {client.close();}
        } else if(op=='introExpired'){
          try {page._nativeCore.verifyIntroBundle(decoded.bundleJson);}
          catch(e){r['refused']=e.runtimeType.toString();}
        } else {
          final owner=page._nativeCore.verifyIntroBundle(decoded.bundleJson);
          _Net01.need(owner.keyId==targets.single.keyId,'owner');
          await page._saveAndroidIntroBundle(owner);
          r['peer']=owner.keyId;
          r['status']=await androidIntroReplyStatus(session,() async {
            try {await page._respondAndroidIntroSession(decoded);}
            catch(e){
              r['refused']=e is RelayHaException?e.code:e.runtimeType.toString();
              rethrow;
            }
          });
        }
      }
      r['after']=await keys();
      return;
    }
