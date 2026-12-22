import React from 'react';
import {View,Text,ScrollView,Image} from 'react-native';
import Markdown from 'react-native-markdown-display';
import {WebView} from 'react-native-webview';

type Props={content:string;mimeType?:string;fileName?:string;uri?:string};
const mono={fontFamily:'monospace' as const,fontSize:13,color:'#F4F6F9'};
function detect(p:Props){const n=(p.fileName||'').toLowerCase(),m=(p.mimeType||'').toLowerCase(),c=p.content.trim();if(m.includes('pdf')||n.endsWith('.pdf'))return 'pdf';if(m.startsWith('image/')||/\.(png|jpe?g|webp|svg)$/.test(n))return 'image';if(m.startsWith('video/')||/\.(mp4|mov|webm)$/.test(n))return 'video';if(m.startsWith('audio/')||/\.(mp3|wav|m4a|aac|ogg)$/.test(n))return 'audio';if(m.includes('html')||n.endsWith('.html')||/^<!doctype html|^<html/i.test(c))return 'html';if(m.includes('json')||n.endsWith('.json')||/^[\[{]/.test(c))return 'json';if(m.includes('csv')||n.endsWith('.csv'))return 'csv';if(/\.(xlsx?|xls)$/.test(n)||m.includes('spreadsheet'))return 'sheet';if(/\.(docx?|zip|pptx?|rar)$/.test(n))return 'binary';if(/\.(tsx?|jsx?|py|java|kt|swift|dart|sql|sh|yaml|yml)$/.test(n)||m.includes('javascript')||m.includes('python'))return 'code';if(/(^# |\n#{1,6} )/.test(c))return 'markdown';return 'text';}
export default function OutputViewer(p:Props){const kind=detect(p);const textColor='#18202C';
 if(kind==='markdown')return <Markdown style={{body:{color:textColor,textAlign:'right',fontSize:15},heading1:{color:textColor},code_block:{backgroundColor:'#172235',color:'#fff'}}}>{p.content}</Markdown>;
 if(kind==='html')return <WebView originWhitelist={['about:blank']} javaScriptEnabled={false} domStorageEnabled={false} allowFileAccess={false} allowingReadAccessToURL={undefined} source={{html:`<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data: https:; style-src 'unsafe-inline'"><body>${p.content.replace(/<script[\s\S]*?<\/script>/gi,'').replace(/\son\w+\s*=\s*(['"]).*?\1/gi,'')}</body>`}} style={{height:520}}/>;
 if(kind==='image'&&p.uri)return <Image source={{uri:p.uri}} resizeMode="contain" style={{width:'100%',height:420}}/>;
 if((kind==='pdf'||kind==='video'||kind==='audio')&&p.uri)return <WebView source={{uri:p.uri}} javaScriptEnabled={false} originWhitelist={['https://*','file://*']} style={{height:520}}/>;
 if(kind==='csv'||kind==='sheet'){const rows=p.content.split(/\r?\n/).filter(Boolean).map(x=>x.split(','));return <ScrollView horizontal><View>{rows.map((r,i)=><View key={i} style={{flexDirection:'row'}}>{r.map((cell,j)=><Text key={j} style={{minWidth:130,padding:10,borderWidth:.5,borderColor:'#aaa',color:textColor,fontWeight:i===0?'700':'400'}}>{cell.replace(/^"|"$/g,'')}</Text>)}</View>)}</View></ScrollView>}
 if(kind==='binary')return <View style={{padding:16}}><Text style={{color:textColor,textAlign:'right'}}>ملف ثنائي: {p.fileName||'غير معروف'} — لا يمكن عرضه كنص.</Text><Text style={{color:'#575C63',textAlign:'right'}}>استخدم التنزيل أو المشاركة لفتحه بالتطبيق المناسب.</Text></View>;
 return <ScrollView horizontal={false} style={{padding:12,backgroundColor:'#172235'}}><Text selectable style={mono}>{kind==='json'?(()=>{try{return JSON.stringify(JSON.parse(p.content),null,2)}catch{return p.content}})():p.content}</Text></ScrollView>;
}
