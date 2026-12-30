  static int? lastBackup;
  static int prune(String prefix,int keep,String? preserve) {
    final files=root.listSync().whereType<File>().where((f)=>f.path.split('/').last.startsWith(prefix)).toList();
    if(!prefix.startsWith('account-auto-')||keep<1||preserve==null ||
        !files.any((f)=>f.path.endsWith('/$preserve')))throw StateError('scope');
    final old=files.where((f)=>!f.path.endsWith('/$preserve')).toList()
      ..sort((a,b)=>b.lastModifiedSync().compareTo(a.lastModifiedSync()));
    for(final f in old.skip(keep-1)){f.deleteSync();}
    return files.length>keep ? files.length-keep:0;
  }
