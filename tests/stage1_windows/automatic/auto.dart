      final prefix=page._automaticHistoryPrefix(page._multiDeviceState!);
      List<File> backups()=>LabFiles.root.listSync().whereType<File>()
        .where((f)=>f.path.split('/').last.startsWith(prefix)).toList();
      page._androidAutoBackupIntervalHours=0;
      page._androidAutoBackupRetentionCount=1;
      await page._maybeRunAndroidAutoBackup(reason:'timer');
      if(backups().isNotEmpty)throw StateError('disabled');
      page._androidAutoBackupIntervalHours=1;
      for(int k=0;k<2;k++){
        page._androidLastLocalBackupAt=DateTime.now().subtract(const Duration(hours:2));
        LabFiles.lastBackup=null;
        await page._maybeRunAndroidAutoBackup(reason:'timer');
        page._androidAutoBackupTimer?.cancel();
        if(LabFiles.lastBackup==null || page._androidLastLocalBackupError!=null ||
            backups().length!=1)throw StateError('due');
        final path=backups().single.path;
        if(k==0)r['first']=hash(backups().single.readAsBytesSync());
        await page._maybeRunAndroidAutoBackup(reason:'app_resumed');
        if(backups().single.path!=path)throw StateError('duplicate');
      }
      r['auto']=true;
      r['retained']=backups().length;
      r['wire']=base64.encode(backups().single.readAsBytesSync());
