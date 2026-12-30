        if(op is "streamSeal" or "streamOpen")
        {
            var n=q.GetProperty("mib").GetInt32();
            Check(n is 64 or 256 or 1024,"size");
            string Digest(string path) {
                Check(Path.GetFullPath(path).StartsWith(Path.GetFullPath(root)+Path.DirectorySeparatorChar,
                    StringComparison.OrdinalIgnoreCase),"file outside test");
                using var input=File.OpenRead(path);
                return Convert.ToHexString(SHA256.HashData(input)).ToLowerInvariant();
            }
            string data,wire;
            using var process=System.Diagnostics.Process.GetCurrentProcess();
            var watch=new System.Diagnostics.Stopwatch();
            r["startRss"]=process.WorkingSet64;
            var cpu=process.TotalProcessorTime;
            if(op=="streamSeal"){
                data=Path.Combine(root,$"sample-{n}.bin");
                using(var dest=File.Open(data,FileMode.CreateNew,FileAccess.Write)){
                    var block=RandomNumberGenerator.GetBytes(1024*1024);
                    for(int i=0;i<n;i++){
                        BitConverter.TryWriteBytes(block.AsSpan(),i);
                        dest.Write(block);
                    }
                }
                cpu=process.TotalProcessorTime;
                watch.Start();
                var generated=await engine.SealFileAsync(targets.Single(),data);
                watch.Stop();
                r["cpuMs"]=(process.TotalProcessorTime-cpu).TotalMilliseconds;
                r["id"]=engine.State.SealedEnvelopes.Last(x=>x.Path==generated).EnvelopeId;
                wire=Path.Combine(root,$"outgoing-{n}.envelope");
                Check(Path.GetFullPath(generated).StartsWith(Path.GetFullPath(root)+Path.DirectorySeparatorChar,
                    StringComparison.OrdinalIgnoreCase),"outside");
                File.Copy(generated,wire);
            } else {
                wire=Path.Combine(root,$"incoming-{n}.envelope");
                watch.Start();
                var opened=await engine.OpenOfflineEnvelopeFileAsync(wire);
                watch.Stop();
                r["cpuMs"]=(process.TotalProcessorTime-cpu).TotalMilliseconds;
                Check(!opened.Duplicate,"duplicate");
                data=opened.Message.AttachmentPath!;
                r["id"]=opened.Message.EnvelopeId;
            }
            process.Refresh();
            r["elapsedMs"]=watch.ElapsedMilliseconds;
            r["peakRss"]=process.PeakWorkingSet64;
            r["bytes"]=new FileInfo(data).Length;
            r["wireBytes"]=new FileInfo(wire).Length;
            r["contentSha"]=Digest(data);
            r["wireSha"]=Digest(wire);
            return;
        }
