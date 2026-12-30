      } else if(action=='diagnostics'){
        final texts=(await db.getMessages()).map((m)=>m.text).toList();
        if(texts.length!=12) throw StateError('diagnostic baseline');
        final log=DiagnosticLogService(directory:Directory('${folder.path}/diagnostics'));
        await log.warn('storage_failure',{
          'error': 'FormatException: ${texts.first}', 'attempt':3,
          'context':[{'detail':texts.last,'stackTrace':texts.first}],
        });
        final output=utf8.decode(await log.exportBytes());
        if(texts.any(output.contains)||!output.contains('<redacted>')||
            !output.contains('"attempt":3')) throw StateError('diagnostic export');
        reply['safe_export']=true;
      } else if(action=='denyApproval'){
        if (state==null || state.isPrimary) throw StateError('role');
        final request=multiDeviceMap(q['request']);
        try {
          await page._multiDeviceClient.approve(request,confirmedChallenge:q['challenge'],contacts:[],snapshotCounter:1);
          throw StateError('unexpected approval');
        } on FormatException catch (e) {
          if(e.message!='Only the primary account device can approve') rethrow;
          reply['not_primary']=true;
        }
      } else if(const {'security','capacity','abortWrite'}.contains(action)){
        final marks=(await db.getMessages()).map((m)=>m.text).toList();
        AndroidDbStore.d7Barrier=() async {
          _Net01.emit({'barrier':'transaction','seq':i,'rows':marks.length});
          await Future<void>.delayed(const Duration(seconds:45));
        };
        reply['proof']=await db.securityProbe(action,d7Password,marks);
        if(action=='security'){
          final sealed=await stateFile.readAsBytes();
          if(marks.any(latin1.decode(sealed).contains)) throw StateError('state marker');
          final copy=Uint8List.fromList(sealed);
          copy[copy.length-1]^=1;
          try {
            await _Net01.channel.invokeMethod<Uint8List>('open',copy);
            throw StateError('changed identity accepted');
          } on PlatformException catch(e) {
            if(e.code!='private')rethrow;
            reply['proof']['identity_rejected']=true;
          }
          final valid=(await _Net01.channel.invokeMethod<Uint8List>('open',sealed))!;
          if(AndroidMultiDeviceState.fromJson(utf8.decode(valid)).deviceKeyId!=state!.deviceKeyId) {
            throw StateError('identity drift');
          }
          reply['proof']['keystore']=await _Net01.channel.invokeMethod<String>('algorithm');
        }
