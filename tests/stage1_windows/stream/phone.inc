    if (op=='streamSeal' || op=='streamOpen') {
      const unit=1024*1024;
      final n=q['mib'] as int;
      _Net01.need([64,256,1024].contains(n),'size');
      Future<String> digest(File f) async => (await crypto.sha256.bind(f.openRead()).first).toString();
      AndroidPickedFile pick(File f) => AndroidPickedFile(name:f.path.split('/').last,
        mime:'application/octet-stream',uri:f.uri.toString(),sizeBytes:f.lengthSync());
      File local(String name)=>LabFiles.local(Uri.file('${LabFiles.root.path}/$name').toString());
      final watch=Stopwatch();
      late File data,wire;
      r['startRss']=ProcessInfo.currentRss;
      if(op=='streamSeal'){
        data=local('sample-$n.bin')..createSync(exclusive:true);
        final block=Uint8List(unit);
        var x=DateTime.now().microsecondsSinceEpoch & 0xffffffff;
        for(int i=0;i<unit;i++){
          x=(1664525*x+1013904223)&0xffffffff;
          block[i]=x>>24;
        }
        final dest=data.openSync(mode:FileMode.writeOnly);
        try {
          for(int i=0;i<n;i++){
            ByteData.sublistView(block).setUint32(0,i);
            dest.writeFromSync(block);
          }
          dest.flushSync();
        } finally {dest.closeSync();}
        watch.start();
        final sealed=await page._createAndroidFileSealResultForPickedFile(targets.single,pick(data));
        watch.stop();
        wire=LabFiles.local(File(sealed.path).uri.toString());
        r['leaf']=wire.path.split('/').last;
        r['id']=sealed.record.envelopeId;
      } else {
        wire=local('incoming-$n.envelope');
        watch.start();
        final opened=await page._importAndroidOfflineStreamEnvelopeFile(pick(wire));
        watch.stop();
        _Net01.need(!opened.duplicate,'duplicate');
        data=LabFiles.local(opened.message.attachmentUri!);
        r['id']=opened.message.envelopeId;
      }
      r['elapsedMs']=watch.elapsedMilliseconds;
      r['peakRss']=ProcessInfo.maxRss;
      r['bytes']=data.lengthSync();
      r['wireBytes']=wire.lengthSync();
      r['contentSha']=await digest(data);
      r['wireSha']=await digest(wire);
      return;
    }
