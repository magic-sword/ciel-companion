// Opt-in, editor-only preview output. No microphone, speech or conversation content.
using System;
using System.Net;
using System.Net.Sockets;
using Ciel.Conversation;
using UnityEditor;
using UnityEngine;

namespace Ciel.EditorTools
{
    [InitializeOnLoad]
    public static class CielCompanionOutput
    {
        const string Menu="CIEL/3D Preview/Send expression and voice level";
        static UdpClient sender;
        static CielConversation conversation;
        static CielExpression expression;
        static double next;
        static float envelope;
        static readonly string[] Names={"neutral","happy","relaxed","surprised","angry","sad",
            "troubled","embarrassed","teary","excited","jitome","thinking"};
        static CielCompanionOutput(){
            EditorApplication.playModeStateChanged+=s=>{if(s==PlayModeStateChange.ExitingPlayMode)Stop();};
            AssemblyReloadEvents.beforeAssemblyReload+=Stop;
        }
        [MenuItem(Menu,true)]
        static bool Validate(){UnityEditor.Menu.SetChecked(Menu,sender!=null);return EditorApplication.isPlaying;}
        [MenuItem(Menu)]
        public static void Toggle(){
            if(sender!=null){Stop();return;}
            conversation=UnityEngine.Object.FindAnyObjectByType<CielConversation>();
            expression=UnityEngine.Object.FindAnyObjectByType<CielExpression>();
            if(!conversation||!expression){Debug.LogWarning("Start Conversation.unity first");return;}
            sender=new UdpClient(AddressFamily.InterNetwork);
            next=0;envelope=0;
            EditorApplication.update+=Tick;
        }
        public static void Stop(){
            EditorApplication.update-=Tick;
            sender?.Close();sender=null;
        }
        static void Tick(){
            if(!conversation||!expression){Stop();return;}
            double now=EditorApplication.timeSinceStartup;
            if(now<next||EditorApplication.isPaused)return;
            next=now+.019;
            Emit(conversation.VoiceLevel,expression.Current);
        }
        public static void Emit(float rms,string mood){
            int id=Array.IndexOf(Names,mood);
            if(sender==null||id<0||float.IsNaN(rms))return;
            rms=Mathf.Clamp01(rms);
            envelope=Mathf.Max(rms,envelope*.94f);
            float intensity=Mathf.Lerp(.56f,1,Mathf.Clamp01(envelope*4));
            byte[] msg=new byte[24];
            BitConverter.GetBytes(8201).CopyTo(msg,0);
            BitConverter.GetBytes(DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()).CopyTo(msg,4);
            BitConverter.GetBytes(id).CopyTo(msg,12);
            BitConverter.GetBytes(intensity).CopyTo(msg,16);
            BitConverter.GetBytes(rms).CopyTo(msg,20);
            try{sender.Send(msg,msg.Length,new IPEndPoint(IPAddress.Loopback,54282));}
            catch(SocketException error){Stop();Debug.LogWarning(error.Message);}
        }
    }
}
