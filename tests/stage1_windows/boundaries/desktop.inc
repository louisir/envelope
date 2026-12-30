        if(op=="edge"){
            var samples=new List<object>();
            var history=JsonSerializer.Serialize(Rows5(engine.State,root));
            var contacts=engine.State.Contacts.Count;
            int Files()=>Directory.GetFiles(root,"*",SearchOption.AllDirectories).Length;
            var count=Files();
            using var process=System.Diagnostics.Process.GetCurrentProcess();
            for(int i=0;i<3;i++){
                foreach(var kind in new[]{"contact","json","base64","group","short"}){
                    var timer=System.Diagnostics.Stopwatch.StartNew();
                    var s=kind switch{
                        "contact"=>new string('X',1024*1024+1),
                        "json"=>new string('[',160)+"0"+new string(']',160),
                        "base64"=>"ENVELOPE_GROUP_STREAM_V1\n!!!\n",
                        "group"=>"ENVELOPE_GROUP_STREAM_V1\n"+new string('A',12*1024*1024+1)+"\n",
                        _=>"{\"version\":"
                    };
                    var input=System.Text.Encoding.ASCII.GetBytes(s);
                    var path=Path.Combine(root,Guid.NewGuid().ToString("N")+".envelope");
                    await File.WriteAllBytesAsync(path,input);
                    string? error=null;
                    try{
                        if(kind=="contact"||kind=="json")native.ParseContact(s);
                        else await engine.OpenOfflineEnvelopeFileAsync(path);
                    }catch(Exception e) when(e is not OutOfMemoryException && e is not OperationCanceledException){
                        error=e.GetType().Name;
                    }finally{File.Delete(path);}
                    timer.Stop();
                    Check(error!=null&&timer.ElapsedMilliseconds<15000,"invalid sample");
                    Check(history==JsonSerializer.Serialize(Rows5(engine.State,root))&&contacts==engine.State.Contacts.Count,"history drift");
                    process.Refresh();
                    samples.Add(new{kind,bytes=input.Length,sha=Hash5(input),error,ms=timer.ElapsedMilliseconds,rss=process.WorkingSet64,peak=process.PeakWorkingSet64,delta=Files()-count});
                }
            }
            r["samples"]=samples;
            return;
        }
        if(op=="again"){
            var data=Convert.FromBase64String(Arg("wire"));
            var path=Path.Combine(root,Guid.NewGuid().ToString("N")+".envelope");
            await File.WriteAllBytesAsync(path,data);
            var initial=engine.State.Messages.Single();
            try{
                var result=await engine.OpenOfflineEnvelopeFileAsync(path);
                r["status"]=result.Duplicate?"duplicate":"accepted";
            }catch(CryptographicException){r["status"]="counter";}
            finally{File.Delete(path);}
            var last=engine.State.Messages.Single();
            Check(initial==last,"duplicate mutation");
            r["id"]=last.EnvelopeId;r["read"]=last.IsRead;r["count"]=1;
            r["sha"]=Hash5(data);r["body"]=Hash(last.Text);
            return;
        }
        if(op=="diag"){
            var paths=new EnvelopePaths(Path.Combine(root,"profile"),Path.Combine(root,"local"));
            var log=new DiagnosticLogService(paths.Logs);
            await log.WriteAsync("info","edge_export");
            var dest=Path.Combine(root,Guid.NewGuid().ToString("N"));
            var export=log.ExportTo(dest);
            var files=Directory.GetFiles(export,"envelope-*.jsonl");
            try{
                var raw=string.Join("\n",files.Select(File.ReadAllText));
                var hits=q.GetProperty("markers").EnumerateArray().Any(e=>raw.Contains(e.GetString()!))||raw.Contains(engine.State.Identity!.IdentityJson);
                Check(!hits&&raw.Contains("edge_export"),"export");
                r["exportBytes"]=files.Sum(f=>new FileInfo(f).Length);r["hits"]=hits;r["records"]=files.Sum(f=>File.ReadAllLines(f).Length);
            }finally{foreach(var f in files)File.Delete(f);Directory.Delete(export);Directory.Delete(dest);}
            return;
        }
