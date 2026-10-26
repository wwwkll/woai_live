import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window
import QtMultimedia
import QtQuick.Dialogs

ApplicationWindow {
    id: root
    visible: true
    width: 1250; height: 820; minimumWidth: 980; minimumHeight: 680
    title: "Woai Live · v0.5 工作台"
    color: "#edf2f5"
    property var state: JSON.parse(bridge.statusJson)
    property var avatarList: JSON.parse(bridge.avatarsJson)
    property bool closingAllowed: false
    property var session: state.session
    property var current: state.current
    property var next: state.next
    property var overlayStyle: JSON.parse(bridge.overlayStyleJson)
    property var overlayRect: JSON.parse(bridge.overlayRectJson)
    property bool positionEditing: false
    onClosing: function(close) { if (session && !closingAllowed) { close.accepted=false; exitDialog.open() } }
    Connections { target: bridge; function onSent() { message.clear() } }
    header: Rectangle {
        color: "#142c3c"; height: 86
        RowLayout { anchors.fill: parent; anchors.margins: 20
            Column { spacing: 7
                Label { text: "WOAI LIVE · 运行工作台"; font.pixelSize: 21; font.bold:true; color:"white" }
                Label { textFormat:Text.PlainText; text: (root.state.avatar.name || "未配置人物") + " · 配置 v" + (root.state.avatar.version || 1) + " · " + (root.session ? root.session.status : "未开始"); color:"#aac4d3" }
            }
            Item { Layout.fillWidth:true }
            Button { text:"打开后台 ↗"; onClicked: bridge.openAdmin() }
            Button { text:"纯画面窗口"; onClicked: mirror.visible=true }
            Button { text:"平台接收 / 推流"; onClicked:liveDialog.open() }
            Button { text:"编排测试"; enabled:!root.session; onClicked:{bridge.enterTest(startAvatar.currentValue||"");testDialog.open()} }
        }
    }
    ColumnLayout { anchors.fill:parent; anchors.margins:20; spacing:14
        Rectangle { Layout.fillWidth:true; height:48; color:"#fff4d8"; radius:5
            Label { anchors.centerIn:parent; text:root.state.simulation===false ? "真实服务模式 · 流式口型缓冲后开播 · 缓冲时音画同步暂停，完整播放动作收尾" : "模拟模式 · 测试音与合成画面，不代表真实语音、口型、设备精度或性能通过"; color:"#7c5b1d" }
        }
        RowLayout { Layout.fillWidth:true
            Label { text:"开播数字人" }
            ComboBox { id:startAvatar; Layout.preferredWidth:170; model:root.avatarList; textRole:"name"; valueRole:"id"; enabled:!root.session && root.state.connected && !root.state.pending }
            Label { textFormat:Text.PlainText; text:"场景：" + (root.avatarList[startAvatar.currentIndex]?.scene_name || "历史待整理") + "（后台切换）" }
            Button { text:"开始会话"; enabled:!root.session && root.state.connected && !root.state.pending && !!startAvatar.currentValue; onClicked:bridge.startSession(startAvatar.currentValue) }
            Button { text:root.session && ["paused","faulted"].indexOf(root.session.status)>=0 ? "恢复" : "暂停"; enabled:root.session && ["running","paused","faulted"].indexOf(root.session.status)>=0 && !root.state.pending; onClicked:bridge.command(root.session.status==="paused" || root.session.status==="faulted" ? "resume" : "pause") }
            Button { text:"结束会话"; enabled:root.session && root.session.status!=="ending"; onClicked:endDialog.open() }
            Item { Layout.fillWidth:true }
            CheckBox { text:"显示当前回复弹幕"; checked:root.state.avatar.overlay!==false; onToggled:bridge.overlay(checked) }
        }
        RowLayout { Layout.fillWidth:true; Layout.fillHeight:true; spacing:18
            ColumnLayout { Layout.fillWidth:true; Layout.fillHeight:true
                RowLayout { Layout.fillWidth:true
                    Button { text:"回应弹幕样式"; onClicked: { bridge.refreshOverlayPreview(); styleDialog.open() } }
                    Button { text:root.positionEditing ? "完成位置调整" : "拖动弹幕位置"; checkable:true; checked:root.positionEditing; onClicked:{root.positionEditing=!root.positionEditing;bridge.refreshOverlayPreview()} }
                    Label { text:root.positionEditing ? "拖动框选区域，松开后保存" : ""; color:"#587184" }
                }
                Rectangle { Layout.fillWidth:true; Layout.fillHeight:true; color:"#152d3c"; radius:8
                    Image { id:preview; anchors.fill:parent; fillMode:Image.PreserveAspectFit; cache:false; source:"image://frames/"+root.state.frame_id }
                    Item { id:videoArea; objectName:"overlayVideoArea"; width:preview.paintedWidth; height:preview.paintedHeight; anchors.centerIn:parent
                        Rectangle { visible:root.positionEditing; x:root.overlayRect.x*videoArea.width; y:root.overlayRect.y*videoArea.height
                            width:root.overlayRect.width*videoArea.width; height:root.overlayRect.height*videoArea.height
                            color:"#2257b6a5"; border.color:"#57b6a5"; border.width:2
                            Label { visible:!root.state.overlay; anchors.centerIn:parent; text:"拖动当前回应弹幕区域"; color:"white" }
                            MouseArea { anchors.fill:parent; cursorShape:Qt.SizeAllCursor
                                property point startMouse
                                property real startX
                                property real startY
                                onPressed:function(mouse) { startMouse=mapToItem(videoArea,mouse.x,mouse.y);startX=root.overlayRect.x;startY=root.overlayRect.y }
                                onPositionChanged:function(mouse) { if(pressed && videoArea.width>0 && videoArea.height>0) { let p=mapToItem(videoArea,mouse.x,mouse.y);bridge.moveOverlay(startX+(p.x-startMouse.x)/videoArea.width,startY+(p.y-startMouse.y)/videoArea.height) } }
                                onReleased:bridge.saveOverlayStyle(bridge.overlayStyleJson)
                                onCanceled:bridge.saveOverlayStyle(bridge.overlayStyleJson)
                            }
                        }
                    }
                }
                Label { visible:!!bridge.overlayWarning; text:bridge.overlayWarning; color:"#b23d3d"; wrapMode:Text.Wrap; Layout.fillWidth:true }
                Label { text:"最终画布 · 原片声音不混入输出 · 镜像不重复出声"; color:"#6d8291"; font.pixelSize:12 }
                TextArea { id:message; Layout.fillWidth:true; Layout.preferredHeight:105; placeholderText:"输入手动弹幕，Ctrl+Enter 发送；Enter 换行"; wrapMode:TextEdit.Wrap; enabled:root.session && root.session.status==="running" && root.state.connected; onTextChanged:if(text.length>500)text=text.slice(0,500)
                    Keys.onPressed: function(event) { if ((event.modifiers & Qt.ControlModifier) && (event.key===Qt.Key_Return || event.key===Qt.Key_Enter)) { if(message.text.trim().length)bridge.send(message.text);event.accepted=true } }
                }
                RowLayout { Layout.fillWidth:true
                    Label { text:message.text.length+" / 500"; color:"#6d8291" }
                    Item { Layout.fillWidth:true }
                    Button { text:root.state.pending ? "提交中" : "发送弹幕"; enabled:message.enabled && message.text.trim().length>0 && !root.state.pending; onClicked:bridge.send(message.text) }
                }
            }
            ColumnLayout { Layout.preferredWidth:320; Layout.fillHeight:true; spacing:14
                GroupBox { title:"当前回复"; Layout.fillWidth:true
                    ColumnLayout { width:parent.width
                        Label { textFormat:Text.PlainText; text:root.current ? root.current.text : "等待互动"; wrapMode:Text.Wrap; Layout.fillWidth:true }
                        Label { text:root.current ? "配置 v"+root.current.snapshot.config_version+" · "+root.current.status : "静音待机"; color:"#6b8290" }
                        Label { textFormat:Text.PlainText; text:root.current && root.current.decision ? root.current.decision.segments.map(s=>s.text).join("\n") : ""; wrapMode:Text.Wrap; Layout.fillWidth:true }
                    }
                }
                GroupBox { title:"下一条任务"; Layout.fillWidth:true
                    ColumnLayout { width:parent.width
                        Label { textFormat:Text.PlainText; text:root.next ? root.next.text : "准备位空闲"; wrapMode:Text.Wrap; Layout.fillWidth:true }
                        Label { text:root.next ? root.next.status+" · 配置 v"+root.next.snapshot.config_version : "准备位空闲 · 最多提前准备3条"; color:"#6b8290" }
                    }
                }
                GroupBox { title:"队列"; Layout.fillWidth:true
                    RowLayout { width:parent.width
                        Label { text:"回答 " + (((root.state.queues||{}).reply||{}).count||0); font.pixelSize:12 }
                        Item { Layout.fillWidth:true }
                        Label { text:"等待 " + (((root.state.queues||{}).waiting||{}).count||0); font.pixelSize:12; color:"#587184" }
                        Item { Layout.fillWidth:true }
                        Label { text:"语音 " + (((root.state.queues||{}).speech||{}).count||0); font.pixelSize:12; color:"#6b8290" }
                        Item { Layout.fillWidth:true }
                        Label { text:"渲染 " + (((root.state.queues||{}).render||{}).count||0); font.pixelSize:12; color:"#a8792a" }
                    }
                }
                GroupBox { title:"播放队列"; Layout.fillWidth:true
                    ColumnLayout { width:parent.width; spacing:4
                        Label { visible:!(root.state.playback_queue||[]).length; text:"当前没有待播放视频"; color:"#6b8290"; font.pixelSize:12 }
                        Repeater { model:root.state.playback_queue || []
                            delegate:RowLayout { required property var modelData; Layout.fillWidth:true; spacing:6
                                Rectangle { Layout.preferredWidth:40; Layout.preferredHeight:20; radius:3
                                    color:modelData.kind==="idle" ? "#5d7285" : (modelData.kind==="silent" ? "#a8792a" : "#2f7d6e")
                                    Label { anchors.centerIn:parent; text:modelData.tag; color:"white"; font.pixelSize:11 }
                                }
                                ColumnLayout { Layout.fillWidth:true; spacing:0
                                    Label { textFormat:Text.PlainText; text:modelData.state+" · "+modelData.title; elide:Text.ElideRight; Layout.fillWidth:true; font.pixelSize:12 }
                                    Label { textFormat:Text.PlainText; text:modelData.detail; color:"#6b8290"; font.pixelSize:11; elide:Text.ElideRight; Layout.fillWidth:true }
                                }
                            }
                        }
                    }
                }
                Label { textFormat:Text.PlainText; text:root.state.error || root.state.runtime_error || (root.state.connected ? "控制服务已连接" : "控制服务断开，禁止提交和重新开始"); wrapMode:Text.Wrap; color:root.state.error ? "#b23d3d":"#587184"; Layout.fillWidth:true }
                Label { visible:!!root.state.task_error; textFormat:Text.PlainText; text:root.state.task_error ? "最近回复失败："+root.state.task_error : ""; wrapMode:Text.Wrap; color:"#b23d3d"; Layout.fillWidth:true }
                Label { visible:!!root.state.media_warning; textFormat:Text.PlainText; text:root.state.media_warning || ""; wrapMode:Text.Wrap; color:"#8a641b"; Layout.fillWidth:true }
                Label { visible:root.session && (root.session.warnings || []).length > 0; textFormat:Text.PlainText; text:root.session ? "配置预警：" + (root.session.warnings || []).join("；") : ""; wrapMode:Text.Wrap; color:"#8a641b"; Layout.fillWidth:true }
                GroupBox { title:"最近弹幕 · 点击查看详情"; Layout.fillWidth:true; Layout.fillHeight:true
                    ScrollView { anchors.fill:parent
                        ListView { model:root.state.messages || []; clip:true
                            delegate:ItemDelegate {
                                required property var modelData
                                width:ListView.view.width
                                text:(modelData.source ? modelData.source.platform+" · "+modelData.source.display_name+" · " : "手动 · ")+modelData.status+" · "+modelData.text.slice(0,35)
                                onClicked:{bridge.openMessage(modelData.id);messageDetail.open()}
                                contentItem:Text { textFormat:Text.PlainText; text:parent.text; elide:Text.ElideRight; color:"#315065" }
                            }
                        }
                    }
                }
                Label { visible:root.state.simulation!==false; text:"模拟指令：\n/skip 验证跳过\n/fail 验证有限重试与失败\n/long 验证约20秒测试音"; color:"#698191"; lineHeight:1.5 }
            }
        }
    }
    Window { id:mirror; visible:false; width:960; height:540; title:"Woai Live · 纯画面"; color:"black"
        Image { anchors.fill:parent; fillMode:Image.PreserveAspectFit; cache:false; source:mirror.visible ? "image://frames/"+root.state.frame_id : "" }
    }
    component StyleNumber: RowLayout {
        required property string caption
        required property string field
        required property int low
        required property int high
        Label { text:caption; Layout.preferredWidth:130 }
        SpinBox { from:low; to:high; value:styleDialog.draft[field]; editable:true; onValueModified:styleDialog.edit(field,value) }
    }
    component StyleColor: RowLayout {
        required property string caption
        required property string field
        Label { text:caption; Layout.preferredWidth:130 }
        Rectangle { width:26; height:26; color:styleDialog.draft[field]; border.color:"#8194a1"; radius:4 }
        Button { text:styleDialog.draft[field]; onClicked:{colorPicker.field=field;colorPicker.selectedColor=styleDialog.draft[field];colorPicker.open()}
        }
    }
    ColorDialog { id:colorPicker; property string field; title:"选择弹幕颜色"; onAccepted:styleDialog.edit(field,selectedColor.toString()) }
    FontDialog { id:fontPicker; title:"选择弹幕字体"; onAccepted:styleDialog.edit("font",selectedFont.family) }
    Dialog { id:styleDialog; objectName:"overlayStyleDialog"; title:"当前回应弹幕样式"; modal:true; anchors.centerIn:parent; width:660; height:Math.min(root.height-40,740)
        property var draft: Object.assign({},root.overlayStyle)
        function edit(key,value) { let updated=Object.assign({},draft);updated[key]=value;draft=updated }
        onOpened:draft=Object.assign({},root.overlayStyle)
        ColumnLayout { anchors.fill:parent
            Label { text:"预览示例只在此处显示；点击保存后用于最终画面。字号以720像素画布高度为基准。"; wrapMode:Text.Wrap; Layout.fillWidth:true }
            Image { Layout.fillWidth:true; Layout.preferredHeight:160; fillMode:Image.PreserveAspectFit; cache:false; source:styleDialog.opened ? "image://frames/overlay-sample-"+root.state.frame_id : "" }
            ScrollView { Layout.fillWidth:true; Layout.fillHeight:true; clip:true
                ColumnLayout { width:styleDialog.availableWidth-24; spacing:8
                    RowLayout { Label { text:"字体"; Layout.preferredWidth:130 }
                        TextField { text:styleDialog.draft.font||""; onTextEdited:styleDialog.edit("font",text) }
                        Button { text:"选择"; onClicked:fontPicker.open() }
                    }
                    StyleNumber { caption:"字号"; field:"size"; low:12; high:96 }
                    CheckBox { text:"加粗"; checked:styleDialog.draft.bold===true; onToggled:styleDialog.edit("bold",checked) }
                    StyleColor { caption:"文字颜色"; field:"color" }
                    StyleColor { caption:"描边颜色"; field:"outline_color" }
                    StyleNumber { caption:"描边粗细（0关闭）"; field:"outline"; low:0; high:8 }
                    StyleColor { caption:"背景颜色"; field:"background" }
                    StyleNumber { caption:"背景不透明度 %"; field:"opacity"; low:0; high:100 }
                    StyleNumber { caption:"背景圆角"; field:"radius"; low:0; high:60 }
                    StyleNumber { caption:"内边距"; field:"padding"; low:0; high:48 }
                    StyleNumber { caption:"区域宽度 %"; field:"width"; low:15; high:100 }
                    RowLayout { Label { text:"文字对齐"; Layout.preferredWidth:130 }
                        ComboBox { model:["左对齐","居中","右对齐"]; currentIndex:["left","center","right"].indexOf(styleDialog.draft.align); onActivated:styleDialog.edit("align",["left","center","right"][currentIndex]) }
                    }
                }
            }
            Label { visible:!!bridge.overlayWarning; text:bridge.overlayWarning; color:"#b23d3d"; wrapMode:Text.Wrap; Layout.fillWidth:true }
            RowLayout {
                Button { text:"保存并预览"; onClicked:bridge.saveOverlayStyle(JSON.stringify(styleDialog.draft)) }
                Button { text:"关闭"; onClicked:styleDialog.close() }
            }
        }
    }
    Dialog { id:liveDialog; title:"平台接收与推流输出"; modal:true; anchors.centerIn:parent; width:720; height:600
        ColumnLayout { anchors.fill:parent; spacing:12
            Label { text:"接收与推流分别控制。请先在后台“直播平台”配置接入信息。"; wrapMode:Text.Wrap; Layout.fillWidth:true }
            Repeater { model:["bilibili","douyin"]
                delegate:RowLayout { required property string modelData; Layout.fillWidth:true
                    Label { text:modelData==="bilibili"?"B站接收":"抖音事件桥" }
                    Label { text:((root.state.live||{}).states||{})[modelData]?.status||"disconnected" }
                    Button { text:"连接"; onClicked:bridge.liveCommand(modelData,"connect") }
                    Button { text:"断开"; onClicked:bridge.liveCommand(modelData,"disconnect") }
                    Label { textFormat:Text.PlainText; text:((root.state.live||{}).states||{})[modelData]?.error||""; color:"#b23d3d"; wrapMode:Text.Wrap; Layout.fillWidth:true }
                }
            }
            RowLayout { Layout.fillWidth:true
                ComboBox { id:streamPlatform; model:[{name:"B站",value:"bilibili"},{name:"抖音",value:"douyin"}]; textRole:"name"; valueRole:"value" }
                Button { text:"开始推流"; enabled:!!root.session&&!root.state.streaming?.pending&&["connecting","pushing"].indexOf(root.state.streaming?.status)<0; onClicked:bridge.startStreaming(streamPlatform.currentValue) }
                Button { text:"停止推流"; onClicked:bridge.stopStreaming() }
                Label { text:root.state.streaming?.status||"stopped" }
            }
            Label { textFormat:Text.PlainText; text:root.state.streaming?.error||"推流进程输出不代表平台已开播，需在观众端核验。停止推流保留本地会话。"; wrapMode:Text.Wrap; Layout.fillWidth:true; color:"#8a641b" }
            Label { text:"最近礼物 · 仅展示记录，不自动感谢"; font.bold:true }
            ScrollView { Layout.fillWidth:true; Layout.fillHeight:true
                ListView { clip:true; model:(root.state.live||{}).gifts||[]
                    delegate:ItemDelegate { required property var modelData; width:ListView.view.width
                        contentItem:Text { textFormat:Text.PlainText; text:(modelData.test?"[测试] ":"")+modelData.platform+" · "+(modelData.display_name||modelData.viewer_id||"昵称未提供")+" · "+(modelData.gift_name||modelData.gift_id||"礼物信息未提供")+" × "+modelData.quantity; wrapMode:Text.Wrap }
                    }
                }
            }
            RowLayout { Button { text:"打开后台配置"; onClicked:bridge.openAdmin() } Button { text:"关闭"; onClicked:liveDialog.close() } }
        }
    }
    Dialog { id:endDialog; title:"结束会话"; anchors.centerIn:parent; modal:true; standardButtons:Dialog.Ok|Dialog.Cancel
        Label { text:"当前回复播完后结束，未播放任务取消。" }
        onAccepted:bridge.command("end")
    }
    Dialog { id:exitDialog; title:"结束会话后退出"; anchors.centerIn:parent; modal:true; standardButtons:Dialog.Ok|Dialog.Cancel
        Label { text:"当前回复自然结束后关闭工作台。" }
        onAccepted:bridge.endAndClose()
    }
    Dialog { id:messageDetail; title:"消息与任务详情"; modal:true; anchors.centerIn:parent; width:850;height:650
        ColumnLayout { anchors.fill:parent
            ScrollView { Layout.fillWidth:true;Layout.fillHeight:true
                TextArea { readOnly:true; text:bridge.detailJson; wrapMode:TextEdit.Wrap; font.pixelSize:12 }
            }
            Button { text:"关闭";onClicked:messageDetail.close() }
        }
    }
    Dialog {
        id:testDialog; title:"编排测试 · 独立游标，不调用模型"; modal:true; anchors.centerIn:parent
        width:900; height:700
        property var options: JSON.parse(bridge.testOptions)
        property var plan: JSON.parse(bridge.testJson)
        property int index:0
        property bool stale:true
        property bool playing:false
        onClosed:{testPlayer.stop();playing=false;bridge.leaveTest()}
        function loadClip() {
            if(!plan.segments || index>=plan.segments.length){playing=false;testPlayer.stop();return}
            let segment=plan.segments[index]
            testPlayer.source=plan.sources[segment.asset_id].url
            testPlayer.playbackRate=segment.speed
        }
        ColumnLayout { anchors.fill:parent; spacing:10
            RowLayout { Layout.fillWidth:true
                Label { text:"起始姿态" }
                ComboBox { id:testStart; model:testDialog.options.poses; textRole:"name"; valueRole:"id"; onActivated:testDialog.stale=true }
                Label { text:"结束姿态" }
                ComboBox { id:testEnd; model:testDialog.options.poses; textRole:"name"; valueRole:"id"; onActivated:testDialog.stale=true }
                Label { text:"目标秒数" }
                SpinBox { id:testDuration; from:1; to:60; value:10; onValueModified:testDialog.stale=true }
            }
            RowLayout { Layout.fillWidth:true
                ComboBox { id:testMode; model:["按类别","指定素材"]; onActivated:testDialog.stale=true }
                TextField { id:testCategory; text:"普通说话"; visible:testMode.currentIndex===0; onTextEdited:testDialog.stale=true }
                ComboBox { id:testAsset; model:testDialog.options.assets; textRole:"name"; valueRole:"id"; visible:testMode.currentIndex===1; onActivated:testDialog.stale=true }
                Button { text:"生成编排"; onClicked:{testPlayer.stop();testDialog.playing=false;testDialog.stale=false;bridge.generateTest(JSON.stringify({start:testStart.currentValue||"",end:testEnd.currentValue||"",duration:testDuration.value,seed:1,category:testMode.currentIndex===0?testCategory.text:null,asset_id:testMode.currentIndex===1?testAsset.currentValue:null}))} }
            }
            Label { text:testDialog.stale?"参数已变更，请重新编排":(testDialog.plan.segments?"预计总时长 "+testDialog.plan.duration.toFixed(2)+" 秒 · "+testDialog.plan.segments.length+" 段":"请选择已绑定的姿态，生成后再播放"); color:"#567384" }
            Rectangle { Layout.fillWidth:true; Layout.preferredHeight:280; color:"black"
                VideoOutput { id:testVideo; anchors.fill:parent; fillMode:VideoOutput.PreserveAspectFit }
            }
            RowLayout {
                Button { text:"播放 / 重新播放"; enabled:!testDialog.stale && !!testDialog.plan.segments; onClicked:{testDialog.index=0;testDialog.playing=true;testDialog.loadClip()} }
                Button { text:testDialog.playing?"暂停":"继续"; enabled:!!testDialog.plan.segments&&!testDialog.stale; onClicked:{testDialog.playing=!testDialog.playing;if(testDialog.playing)testPlayer.play();else testPlayer.pause()} }
                Label { text:"原片静音；没有假语音；不改变正式会话与记忆"; color:"#718593" }
            }
            ScrollView { Layout.fillWidth:true; Layout.fillHeight:true
                TextArea { readOnly:true; text:JSON.stringify(testDialog.plan,null,2); wrapMode:TextEdit.Wrap; font.pixelSize:11 }
            }
            Label { text:root.state.error||""; color:"#b23d3d"; wrapMode:Text.Wrap; Layout.fillWidth:true }
            Button { text:"退出测试"; onClicked:testDialog.close() }
        }
        MediaPlayer {
            id:testPlayer; videoOutput:testVideo; audioOutput:AudioOutput { muted:true }
            onMediaStatusChanged: {
                if(mediaStatus===MediaPlayer.LoadedMedia && testDialog.playing) {
                    let segment=testDialog.plan.segments[testDialog.index]
                    position=testDialog.plan.sources[segment.asset_id].trim_start*1000
                    play()
                }
            }
            onPositionChanged: {
                if(testDialog.playing && testDialog.plan.segments) {
                    let segment=testDialog.plan.segments[testDialog.index]
                    if(segment && position>=testDialog.plan.sources[segment.asset_id].trim_end*1000-20) {
                        pause();testDialog.index++;testDialog.loadClip()
                    }
                }
            }
        }
    }
}
