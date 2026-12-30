// Local test only. Run in the Companion project with no connection on start.
using System;
using System.IO;
using System.Reflection;
using System.Text;
using UnityEngine;
using UnityEditor;
using UnityEditor.SceneManagement;
using Ciel.Conversation;
using LiveKit.Proto;

namespace Ciel.EditorTools
{
    [InitializeOnLoad]
    public static class CielOutputCheck
    {
        const string Key="CielOutputCheck.Active";
        const BindingFlags Hidden=BindingFlags.Instance|BindingFlags.NonPublic;
        static CielConversation app;
        static AgentVoiceMeter meter;
        static MethodInfo read,receive;
        static byte[] pcm;
        static double start;
        static int previous=-1,seq;
        static CielOutputCheck(){if(SessionState.GetBool(Key,false))EditorApplication.update+=Tick;}
        public static void Run(){
            EditorSceneManager.OpenScene("Assets/Scenes/Conversation.unity");
            foreach(var c in UnityEngine.Object.FindObjectsByType<CielConversation>()){
                var data=new SerializedObject(c);
                data.FindProperty("_connectOnStart").boolValue=false;
                data.ApplyModifiedPropertiesWithoutUndo();
            }
            SessionState.SetBool(Key,true);EditorApplication.update+=Tick;
            EditorApplication.EnterPlaymode();
        }
        static void Tick(){
            if(!SessionState.GetBool(Key,false)||!EditorApplication.isPlaying)return;
            try{
                if(!app){
                    app=UnityEngine.Object.FindAnyObjectByType<CielConversation>();
                    if(!app)return;
                    var file=Environment.GetEnvironmentVariable("CIEL_SAMPLE_FILE");
                    pcm=File.ReadAllBytes(file);
                    meter=new GameObject("Test reply").AddComponent<AgentVoiceMeter>();
                    typeof(CielConversation).GetField("_meter",Hidden).SetValue(app,meter);
                    read=typeof(AgentVoiceMeter).GetMethod("OnAudioFilterRead",Hidden);
                    receive=typeof(CielConversation).GetMethod("OnDataReceived",Hidden);
                    CielCompanionOutput.Toggle();
                    start=EditorApplication.timeSinceStartup;return;
                }
                double t=EditorApplication.timeSinceStartup-start;
                int n=(int)(t*48000);
                if(t>=15.0){Debug.Log("F082 COMPANION PASS "+seq);End(seq==4?0:1);return;}
                var sample=new float[1600];
                for(int i=0;i<sample.Length&&44+2*(n+i)+1<pcm.Length;i++)
                    sample[i]=BitConverter.ToInt16(pcm,44+2*(n+i))/32768f;
                read.Invoke(meter,new object[]{sample,1});
                int id=t<.45?0:t<4.12?1:t<10.54?2:3;
                if(id==previous)return;
                previous=id;
                string name=new[]{"neutral","surprised","embarrassed","troubled"}[id];
                var expires=DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()+8500;
                string json=$"{{\"v\":2,\"type\":\"character.expression\",\"seq\":{++seq},\"expression\":\"{name}\",\"ttl_ms\":8500,\"expires_unix_ms\":{expires},\"priority\":0,\"intensity\":1}}";
                receive.Invoke(app,new object[]{Encoding.UTF8.GetBytes(json),null,DataPacketKind.KindReliable,"ciel.event"});
            }catch(Exception e){Debug.LogException(e);End(1);}
        }
        static void End(int code){
            CielCompanionOutput.Stop();SessionState.SetBool(Key,false);
            EditorApplication.update-=Tick;EditorApplication.Exit(code);
        }
    }
}
