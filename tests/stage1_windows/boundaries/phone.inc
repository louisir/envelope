    if(op=='edge'){
      final samples=<Map<String,Object?>>[];
      final history=jsonEncode(await rows5());
      final contacts=(await db.getChatDirectory()).contacts.length;
      final before=LabFiles.root.listSync().length;
      for(var i=0;i<3;i++){
        for(final kind in ['contact','json','base64','group','short']){
          final watch=Stopwatch()..start();
          final s=switch(kind){
            'contact'=>'X'*(1024*1024+1),
            'json'=>'['*160+'0'+']'*160,
            'base64'=>'ENVELOPE_GROUP_STREAM_V1\n!!!\n',
            'group'=>'ENVELOPE_GROUP_STREAM_V1\n'+'A'*(_androidMaximumOfflineEnvelopeLineCharacters+1)+'\n',
            _=>'{"version":',
          };
          final input=Uint8List.fromList(ascii.encode(s));
          final sample=picked(input);
          String? error;
          try{
            if(kind=='contact'||kind=='json'){
              page._nativeCore.parseContact(s);
            }else{
              await page._importAndroidOfflineEnvelopeFileCore(sample);
            }
          }catch(e){error=e.runtimeType.toString();}
          finally{LabFiles.remove(sample.uri);}
          watch.stop();
          _Net01.need(error!=null&&watch.elapsedMilliseconds<15000,'invalid sample');
          _Net01.need(history==jsonEncode(await rows5())&&contacts==(await db.getChatDirectory()).contacts.length&&LabFiles.root.listSync().length==before,'history drift');
          samples.add({'kind':kind,'bytes':input.length,'sha':hash5(input),'error':error,'ms':watch.elapsedMilliseconds,'rss':ProcessInfo.currentRss,'peak':ProcessInfo.maxRss,'delta':LabFiles.root.listSync().length-before});
        }
      }
      r['samples']=samples;
      return;
    }
    if(op=='again'){
      final data=base64.decode(q['wire'] as String);
      final f=picked(data);
      final before=await db.getMessages();
      String status='handled';
      try{await page._importAndroidOfflineEnvelopeFileCore(f);}
      catch(e){status=e.runtimeType.toString();}
      finally{LabFiles.remove(f.uri);}
      final after=await db.getMessages();
      _Net01.need(before.length==after.length&&before.single.envelopeId==after.single.envelopeId&&before.single.isRead==after.single.isRead&&before.single.text==after.single.text,'duplicate mutation');
      r.addAll({'id':after.single.envelopeId,'read':after.single.isRead,'count':after.length,'sha':hash5(data),'status':status,'body':_Net01.digest(after.single.text)});
      return;
    }
    if(op=='diag'){
      final service=page._diagnosticLog!;
      await service.info('edge_export');
      final export=await service.exportBytes();
      final raw=utf8.decode(export);
      final hits=(q['markers'] as List).any((e)=>raw.contains(e as String))||raw.contains(recovery)||raw.contains(databasePassword)||raw.contains(me.identityJson);
      _Net01.need(!hits&&raw.contains('edge_export'),'export');
      r.addAll({'exportBytes':export.length,'hits':hits,'records':raw.split('\n').where((s)=>s.isNotEmpty).length});
      return;
    }
