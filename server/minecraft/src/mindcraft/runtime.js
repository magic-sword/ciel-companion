// Mindcraft owns the body. This adapter translates CIEL's ownership/result contract.
import { join } from 'node:path';
import { inventory } from '../world/inventory-sync.js';
import { Vec3 } from 'vec3';
import { doorToggle, feetCell, beginPlacement, placementReport, placementObstacle, PlacedBlocks, protectBuildingRoutes } from '../world/placement.js';
import { craftReport, itemCraft, materialEvidence } from '../world/crafting.js';
import { preferExposedBlocks, awaitArrivalPickup, awaitBreakPickup, awaitLastPickup, collectionReport, inventoryDelta } from '../world/collection.js';
import { BodyCommands } from '../body-command.js';
import { protectCraftMaterials } from '../world/craft-route.js';
import { awaitSmeltOutput, smeltShortage } from '../world/smelting.js';
import { depthBeforeBedrock, shaftExit, syncDirectDig } from '../world/dig-sync.js';
import { ActionScope } from './action-scope.js';
import { alignPlayerCollision } from '../player-physics.js';
import { indexUniformSections } from '../search-palette.js';
import { confirmedCrafting } from '../craft-sync.js';
import { CielModel } from './ciel-model.js';
import { SessionModel } from './session-model.js';
import { cacheLayout } from './prompt-layout.js';
import { executeCommand, blacklistCommands } from '../vendor/mindcraft/src/agent/commands/index.js';
import defaultSettings from '../vendor/mindcraft/settings.js';
import { setSettings } from '../vendor/mindcraft/src/agent/settings.js';
import { getItemCraftingRecipes, initBot } from '../vendor/mindcraft/src/utils/mcdata.js';
import { initModes } from '../vendor/mindcraft/src/agent/modes.js';

const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
// A right click while placing can open the supporting block's UI. Mindcraft
// can also return from smelting without closing the furnace on missing fuel.
// Mineflayer updates the open window instead of bot.inventory until it closes.
export async function closeActionWindow(bot, previous, command) {
  const current = bot?.currentWindow;
  if (!current || current === previous) return;
  const furnace = ['minecraft:furnace', 'minecraft:blast_furnace', 'minecraft:smoker'].includes(current.type);
  if (command.placementStart || (command.smelt && furnace)) {
    await bot.closeWindow(current);
    return current.type;
  }
}

// The words of a reply without its commands (upstream's command form: !name or !name(args)).
export const spoken = text => String(text ?? '').replace(/!\w+(?:\((?:[^)"]|"[^"]*")*\))?/g, '').replace(/[ \t]+\n/g, '\n').trim();
// A reply that ends asking something leaves the work to the owner's answer.
export const asks = text => /[?？]$/.test(spoken(text));
// Upstream's self-prompting message (self_prompter.js), to tell its replies from the owner's and the modes'.
const SELF_PROMPT = /^You are self-prompting with the goal:/;
class Failed extends Error {
  constructor(reason, note) { super(reason); this.note = note; }
}
// Extra commands to block, e.g. '!obtainItem' to measure Mindcraft without the plan executor.
export function blockedActions(env = process.env) {
  const extra = (env.CIEL_MINDCRAFT_BLOCKED_ACTIONS || '').split(',').map(name => name.trim()).filter(Boolean);
  if (extra.some(name => !/^![A-Za-z]+$/.test(name))) throw new Error('Invalid CIEL_MINDCRAFT_BLOCKED_ACTIONS');
  return [...new Set([...defaultSettings.blocked_actions, ...extra])];
}

// Upstream Mindcraft restarts its process after a successful !smeltItem only to refresh the
// inventory. CIEL owns the connection, so it resyncs the inventory window and keeps playing;
// every other exit request still stops the body.
const INVENTORY_RESTART = 'Safely restarting to update inventory.';
export function nativeExit(bot, stop, timeoutMs = 3000) {
  return msg => {
    if (msg !== INVENTORY_RESTART) return stop(msg);
    if (typeof bot._syncWindow !== 'function') return;
    let timer;
    const expired = new Promise(resolve => { timer = setTimeout(resolve, timeoutMs); });
    return Promise.race([bot._syncWindow(bot.inventory), expired])
      .catch(e => console.warn('Inventory resync failed:', e.message)).finally(() => clearTimeout(timer));
  };
}

export function createMindcraftBot(options) {
  setSettings({ ...defaultSettings, ...options, blocked_actions: blockedActions(), minecraft_version: options.version });
  return initBot(options.username);
}

// The eye as Mindcraft's camera: capture() returns the JPEG of the current view.
export function eyeCamera(eye) {
  return { async capture() {
    const seen=await eye.look();
    if(!seen?.jpeg)throw new Error(`Could not see: ${seen?.error ?? 'no image'}.`);
    return seen.jpeg;
  } };
}

// World API coordinates identify cells. Keep the fork's camera and actual cursor ray.
export async function createVision(agent, eye, centerBlock) {
  const { VisionInterpreter } = await import('../vendor/mindcraft/src/agent/vision/vision_interpreter.js');
  class BodyVision extends VisionInterpreter {
    async lookAtPosition(x, y, z) {
      const centered = centerBlock();
      if (centered === undefined || !this.allow_vision || !agent.prompter.vision_model.sendVisionRequest)
        return super.lookAtPosition(x, y, z);
      // Standing still to look is intentional. Do not let the movement watchdog relocate us.
      const modes = agent.bot.modes;
      modes.pause('unstuck');
      try {
        return await (centered ? this.lookAtCell(x, y, z) : super.lookAtPosition(x, y, z));
      } finally {
        modes.unpause('unstuck');
      }
    }

    async lookAtCell(x, y, z) {
      await agent.bot.lookAt(new Vec3(x + 0.5, y + 0.5, z + 0.5));
      const image = await this.camera.capture();
      return `Looking at coordinate ${x}, ${y}, ${z}\nImage analysis: "${await this.analyzeImage(image)}"`;
    }
  }
  return new BodyVision(agent, Boolean(eye), eye ? eyeCamera(eye) : null);
}

export class MindcraftRunner extends BodyCommands {
  async bindCore(url, token) {
    await this.ready;
    const old=this.coreModel;
    if(old) {await this.stop('rebound');this.coreModel=null;await old.cancel();}
    if(this.agent) {
      const { History }=await import('../vendor/mindcraft/src/agent/history.js');
      const { MemoryBank }=await import('../vendor/mindcraft/src/agent/memory_bank.js');
      this.agent.history=new History(this.agent);
      this.agent.memory_bank=new MemoryBank();
      this.agent.npc.data.goals=[];this.agent.npc.data.curr_goal=null;
    }
    const model = new CielModel(null, url, {token});
    this.coreModel = model;
    if(!this.agent || !this.referenceTemplate) return {status:'unavailable'};
    const reference = await this.agent.prompter.replaceStrings(this.referenceTemplate, []);
    return model.prepareReference(reference);
  }
  async unbindCore() {
    const model=this.coreModel; this.coreModel=null;
    // Revocation already aborts local inference and rejects late results. The
    // conversation API can legitimately have closed before the MCP disconnect.
    try { await model?.cancel(); }
    catch (e) { console.warn('CIEL session closed before cancellation acknowledgement'); }
  }
  constructor(report, owner, { eye = null } = {}) {
    super({ report, available: () => Boolean(this.bot?.entity), run: c => this.execute(c),
      halt: () => this.haltExecution() });
    this.owner = owner;
    this.eye = eye;
    this.bot = null;
    this.modeActions = new Set();
    this.replying = 0;
  }

  // A mode that interrupts an action (unstuck, self-defence) asks the model again on its own,
  // outside the work's first message. The work is not over until those replies are handled.
  bindSpeech(agent) {
    // Only model responses pass through routeResponse. openChat is also used by
    // fixed mode narration, so it must not be treated as the model's own speech.
    agent.openChat=async()=>{};
    agent.routeResponse=async(_source,message)=>{
      const c=this.current;
      if(agent.shut_up || !c || c.token.cancelled)return;
      this.nativeResponse=String(message).trim();
      const text=spoken(this.nativeResponse);
      if(text)this.report('activity',{id:c.id,request_id:c.request_id,command_scope:c.scope??'',
        stage:'said',command:'',text});
    };
  }

  trackReplies(agent) {
    const handleMessage = agent.handleMessage.bind(agent);
    agent.handleMessage = async (...args) => {
      // Driven through the world API, nothing in the body asks a model: a mode that interrupted an
      // action, or any other prompt, becomes an event for the caller's own loop (src/world/).
      if (this.direct && !this.coreModel) {
        this.report('event', { kind: 'body_message', source: String(args[0] ?? ''), text: String(args[1] ?? '').slice(0, 1000) });
        return false;
      }
      this.replying++;
      try {
        const used = await handleMessage(...args);
        // Carrying on by itself, the model answered with words only: it is talking to the owner, not acting.
        // Stop at once (upstream waits three times, voicing each) and leave the work to the owner or to Ciel.
        const c = this.selfPrompting;
        if (c && !used && args[0] === 'system' && SELF_PROMPT.test(String(args[1] ?? ''))) {
          c.stalled = true;
          void agent.self_prompter.stop(false);
        }
        return used;
      } finally { this.replying--; }
    };
  }

  async settle(c) {
    while(!c.token.cancelled && (this.agent.actions.executing || this.agent.self_prompter.loop_active
        || this.agent.self_prompter.isActive() || this.modeActions.size || this.replying)) await pause(100);
  }

  attach(bot) {
    clearInterval(this.timer);
    this.bot = bot;
    if (!bot) return;
    this.placedBlocks = new PlacedBlocks(bot);
    alignPlayerCollision(bot);
    indexUniformSections(bot);
    confirmedCrafting(bot);
    protectCraftMaterials(bot, () => this.bot === bot ? this.current?.craft : null);
    protectBuildingRoutes(bot, () => this.bot === bot ? this.current : null, this.placedBlocks);
    preferExposedBlocks(bot, () => this.bot === bot ? this.current : null);
    if (process.env.CIEL_BENCH_IMMEDIATE_DIG !== '1') {
      syncDirectDig(bot, () => this.bot === bot ? this.current : null);
    }
    this.blocked = false;
    this.actionScope = new ActionScope(bot);
    bot.output = '';
    bot.interrupt_code = false;
    // Game memory kept across restarts (the base), one file per world (server address).
    bot.baseFile = process.env.CIEL_BODY_DATA
      ? join(process.env.CIEL_BODY_DATA, `base-${String(process.env.MC_HOST ?? 'local').replace(/[^\w.-]/g, '_')}-${process.env.MC_PORT ?? '25565'}.json`)
      : null;
    bot.lastDamageTime = 0;
    bot.lastDamageTaken = 0;
    let health = bot.health;
    bot.on('health', () => {
      if (bot.health < health) {
        bot.lastDamageTime = Date.now(); bot.lastDamageTaken = health - bot.health;
      }
      health = bot.health;
    });
    bot.autoEat.options = { ...bot.autoEat.options, priority: 'foodPoints', startAt: 14,
      bannedFood: ['rotten_flesh', 'spider_eye', 'poisonous_potato', 'pufferfish', 'chicken'] };
    this.ready = this.initializeAgent(bot);
    // Attachment is synchronous for the connection layer; command execution
    // awaits component initialization and receives any startup error.
    this.ready.catch(e => console.warn('Mindcraft initialization failed:', e.message));
  }

  async initializeAgent(bot) {
    const { Agent } = await import('../vendor/mindcraft/src/agent/agent.js');
    const { Task } = await import('../vendor/mindcraft/src/agent/tasks/tasks.js');
    const agent = new Agent();
    const provider = new SessionModel(()=>({model:this.bot===bot?this.coreModel:null,token:this.current?.token}),
      ()=>{if(this.current)this.activity(this.current,'thinking');});
    await agent.initializeComponents({name:bot.username,model:'ciel'}, {chat:provider});
    if(this.bot!==bot)return;
    // Same upstream wording, fixed lines first: CIEL caches them once per bound session.
    const layout=cacheLayout(agent.prompter.profile.conversing);
    agent.prompter.profile.conversing=layout.template;
    this.referenceTemplate=layout.reference;
    this.agent=agent;
    agent.bot=bot;
    this.trackReplies(agent);
    agent.onCommand=command=>{
      if(!this.current)return;
      if(command==='!endGoal')this.current.goalEnded=true;   // the model said the work is done
      this.activity(this.current,'executing',command);
    };
    // The plan graph the executor shows (planview.js), for the app's plan view (ciel/tasks.js).
    bot.reportPlan=plan=>{const c=this.current;if(c&&!c.token.cancelled)this.report('activity',{id:c.id,
      request_id:c.request_id,command_scope:c.scope??'',stage:'plan',command:'',plan});};
    // A plan's own estimate of its remaining time, for the work's deadline (ciel/tasks.js).
    bot.reportEstimate=seconds=>{const c=this.current;if(c&&!c.token.cancelled)this.report('activity',{id:c.id,
      request_id:c.request_id,command_scope:c.scope??'',stage:'estimate',command:'',seconds:Math.round(seconds)});};
    agent.task=new Task(agent,null,Date.now());
    agent.vision_interpreter = await createVision(agent, this.eye, () => this.current?.centerBlock);
    agent.blocked_actions=blockedActions();
    if(agent.blocked_actions.length>defaultSettings.blocked_actions.length)console.log('Blocked commands:',agent.blocked_actions.join(', '));
    blacklistCommands(agent.blocked_actions);
    // Transport and process lifecycle belong to CIEL; planning belongs to Agent.
    this.bindSpeech(agent);
    agent.cleanKill=nativeExit(bot,()=>{this.blocked=true;this.interrupt(bot);bot.quit('Mindcraft stopped');});
    const requestInterrupt=agent.requestInterrupt.bind(agent);
    agent.requestInterrupt=()=>{requestInterrupt();this.actionScope.interrupt();};
    const nativeRun=agent.actions.runAction.bind(agent.actions);
    agent.actions.runAction=(label,fn,options={})=>{
      const c=this.current;
      if(!(this.coreModel || this.direct) || c?.token.cancelled)return Promise.resolve({success:false,interrupted:true});
      // Keep upstream results and timeout choices intact. Only revoke stale I/O.
      const pending=nativeRun(label,()=>this.actionScope.run(()=>{
        if (c?.placement && (label === 'action:placeHere' || label === 'action:placeBlockAt')) {
          c.placementStart = beginPlacement(bot, c.placement);
          if (placementObstacle(c.placementStart)) return;
        }
        return fn();
      }),options);
      this.modeActions.add(pending);
      pending.then(()=>this.modeActions.delete(pending),()=>this.modeActions.delete(pending));
      return pending;
    };
    initModes(agent);
    // Only the dedicated drop study isolates deliberate movement from idle pickups.
    if (process.env.CIEL_BENCH_MANUAL_DROPS === '1') bot.modes.setOn('item_collecting', false);
    agent.npc.init();
    bot.on('idle',()=>{
      if((this.coreModel || this.direct)&&!agent.shut_up){bot.clearControlStates();bot.modes.unPauseAll();}
    });
    let ticking=false,previous=Date.now();
    this.timer=setInterval(async()=>{
      if(ticking || this.bot!==bot || !(this.coreModel || this.direct) || !bot.entity || this.current?.token.cancelled)return;
      ticking=true;
      const now=Date.now();
      try {await agent.update(now-previous);}
      catch(e){console.warn('Mindcraft update failed:',e.message);}
      finally{previous=now;ticking=false;}
    },300);
    this.timer.unref?.();
  }

  interrupt(bot = this.bot) {
    if (!bot) return;
    this.actionScope?.interrupt();
    bot.deadlineStop = null;   // a plan step's deadline must not lower this stop again
    bot.interrupt_code = true;
    bot.pathfinder.setGoal(null);
    bot.clearControlStates();
    bot.stopDigging();
    bot.pvp.stop();
    void Promise.resolve(bot.collectBlock.cancelTask()).catch(() => {});
  }

  async haltExecution() {
    this.agent?.shutUp?.();
    if(this.agent?.npc){this.agent.npc.data.goals=[];this.agent.npc.data.curr_goal=null;}
    this.agent?.actions.cancelResume();
    this.interrupt();
    // Physical interruption must not wait for the inference server's acknowledgement.
    await Promise.all([this.coreModel?.cancel(), this.agent?.actions.stop(), this.agent?.self_prompter?.stop()]);
    await this.agent?.self_prompter?.stopLoop();
    await this.waitModes();
    await this.actionScope?.settle();
    this.interrupt();
  }

  async waitModes() {
    while (this.modeActions.size) await Promise.all([...this.modeActions]);
  }

  waitForDefense() { return this.waitModes(); }

  doing() {
    const c = this.current;
    return c ? { id: c.id, skill: c.skill, args: c.args } : null;
  }


  async pursue(c) {
    if(!this.coreModel)throw new Failed('core_unavailable');
    this.nativeResponse='';
    this.agent.shut_up=false;
    this.activity(c,'thinking');
    // The upstream loop owns interpretation, history, commands and recovery.
    await this.agent.handleMessage(this.owner || 'user',c.args.request);
    await this.settle(c);
    // The model stopped without saying the work is done (!endGoal) and without asking the owner: it carries on
    // by itself (upstream self-prompting toward the request) until it says so. Before, its words alone ended the
    // work, so "I can go on by hand" and "I'll keep going" ended it as if done (2026-11-21).
    if(!c.token.cancelled && !c.goalEnded && !this.bot.pendingChoice && !asks(this.nativeResponse)){
      this.selfPrompting=c;
      try { this.agent.self_prompter.start(c.args.request); await this.settle(c); }
      finally { this.selfPrompting=null; }
    }
    if(c.token.cancelled)throw new Failed(c.token.reason??'stopped');
    // The model left the owner to decide: a plan waits on a choice it did not make, or its last
    // words ask the owner something. Either way the work waits for the reply.
    const choice=this.bot.pendingChoice;
    const waiting=choice?{choice:choice.question,options:Object.keys(choice.options)}
      :asks(this.nativeResponse)?{choice:null,options:[]}:null;
    return {native_finished:true,objective_verified:false,response:spoken(this.nativeResponse),
      ...(c.goalEnded?{goal_done:true}:c.stalled&&!waiting?{stalled:true}:{}),
      ...(waiting?{waiting_owner:waiting}:{}),inventory:inventory(this.bot)};
  }

  // The owner's words during a work, heard like any message from the owner; the pursue loop
  // waits for the reply (trackReplies) and the commands it starts.
  tell(id, text) {
    const c=this.current;
    if(!c||c.id!==id||c.skill!=='pursue'||c.token.cancelled||!this.agent)return false;
    this.activity(c,'thinking');
    void this.agent.handleMessage(this.owner||'user',text).catch(e=>console.warn('Owner message failed:',e.message));
    return true;
  }

  activity(c, stage, command = '') {
    if(!c.token.cancelled)this.report('activity',{id:c.id,request_id:c.request_id,
      command_scope:c.scope??'',stage,command});
  }

  async execute(c) {
    try {
      await this.ready;
      if (c.skill === 'pursue') return { ok: true, note: await this.pursue(c) };
      if (c.skill === 'command') return { ok: true, note: await this.command(c) };
      const note = await this.perform(c);
      return { ok: true, note };
    } catch (e) {
      return { ok: false, reason: c.token.reason ?? (e instanceof Failed ? e.message : 'error'),
        ...(e.note ? { note: e.note } : {}), ...(e instanceof Failed ? {} : { detail: String(e.message).slice(0, 160) }) };
    } finally {
      await this.waitModes();
      this.interrupt();
      await this.actionScope?.settle();
    }
  }

  // One Mindcraft command sent through the world API (src/world/), already checked by the caller.
  // Measure only this command's execution window, after the previous command has settled.
  async command(c) {
    if (!this.direct) throw new Failed('not_direct');
    // A script can finish several no-op placements within one tick. Pace dispatch,
    // keeping Mindcraft's fast-loop shutdown and the script deadline intact.
    if (c.inSkill) {
      const agent = this.agent;
      const remaining = (this.nextSkillAction ?? 0) - performance.now();
      if (remaining > 0) await pause(Math.ceil(remaining));
      if (c.token.cancelled || !this.direct || this.agent !== agent)
        throw new Failed(c.token.reason ?? 'stopped');
      this.nextSkillAction = performance.now() + 50;
    }
    this.agent.shut_up = false;
    this.activity(c, 'executing', c.args.text);
    const bot = this.bot;
    if (c.smelt) {
      const shortage = smeltShortage(bot, c.smelt);
      if (shortage) return { output: `Action output:\n${shortage}\nFurnace kept in inventory.\n` };
    }
    if (c.useOnDrop) {
      throw new Failed('item_requires_contact', { output: 'Action output:\nDropped items are picked up on contact.\n' });
    }
    if (c.breakAt && bot.game?.gameMode === 'survival' && bot.blockAt(new Vec3(...c.breakAt))?.name === 'bedrock') {
      throw new Failed('bedrock', { output: `Action output:\nCannot break bedrock at (${c.breakAt.join(', ')}).\n` });
    }
    if (c.digDown) {
      const depth = depthBeforeBedrock(bot, c.digDown);
      if (depth !== null) {
        const output = depth ? await executeCommand(this.agent, `!digDown(${depth})`) : '';
        if (depth && !output?.includes(`Dug down ${depth} blocks.`))
          return { output: output?.slice(0, 4000) ?? '' };
        throw new Failed('bedrock', { output: `${output || 'Action output:'}\nStopped at bedrock. Requested depth: ${c.digDown}, limit: ${depth}.\n` });
      }
    }
    const rim = c.checkShaft && shaftExit(bot);
    if (rim) {
      const output = await executeCommand(this.agent, `!goToCoordinates(${rim.x}, ${rim.y}, ${rim.z}, 0)`);
      // Pathfinder may finish during the final jump, before the landing tick.
      const landed = () => bot.entity?.onGround && bot.entity.position.floored().equals(rim);
      for (let tick = 0; tick < 10 && bot === this.bot && !c.token.cancelled && !landed(); tick++)
        await pause(50);
      if (bot !== this.bot || c.token.cancelled || !landed()) {
        throw new Failed('surface_not_reached', { output: `${output ?? ''}\nShaft rim not reached at ${rim}.` });
      }
      return { output: `${output ?? ''}\nReached shaft rim at ${rim}.` };
    }
    const converted = c.craftItems && itemCraft(bot, c.craftItems, getItemCraftingRecipes);
    if (converted) c.craft = converted.craft;
    const before = (c.collection || c.craft || c.smelt || c.breakAt || c.destination) && bot?.inventory ? inventory(bot) : null;
    const reserved = c.collection && this.placedBlocks?.reserve(c.collection[0]);
    const toggle = c.useAt && doorToggle(bot, c.useAt);
    const previousWindow = bot?.currentWindow;
    let output, openedWindow;
    try {
      output = await executeCommand(this.agent, converted?.text ?? c.args.text);
    } finally {
      reserved?.release();
      if ((c.placementStart || c.smelt) && bot === this.bot && !c.token.cancelled)
        openedWindow = await closeActionWindow(bot, previousWindow, c);
    }
    const note = { output: typeof output === 'string' ? output.slice(0, 4000) : output ?? '' };
    if (toggle && bot === this.bot) note.door_sync = await toggle(c.token.signal);
    if (c.destination && bot === this.bot && bot?.inventory) {
      const sync = await awaitArrivalPickup(bot, before, c.destination, c.token.signal);
      if (sync) note.arrival_sync = sync;
      if (bot === this.bot && !c.token.cancelled)
        note.movement = { destination: c.destination, feet: feetCell(bot), ...(c.pickupWalk && { pickup_walk: true }) };
    }
    if (c.breakAt && bot === this.bot) this.placedBlocks?.rememberRemoval(c.breakAt, c.removalDrop);
    if (c.breakAt && c.dropSync) {
      note.break_drop_sync = c.dropSync;
    } else if (c.breakAt && bot === this.bot && bot?.inventory) {
      const sync = await awaitBreakPickup(bot, before, c.breakAt, output, c.token.signal);
      if (sync) note.break_sync = sync;
    }
    if (c.smelt && bot === this.bot && bot?.inventory) {
      const sync = await awaitSmeltOutput(bot, before, c.smelt, output, c.token.signal);
      if (sync) note.smelt_sync = sync;
    }
    if (c.placementStart) {
      note.placement = placementReport(bot === this.bot ? bot : null, c.placementStart, output);
      if (openedWindow) note.placement.opened_window = openedWindow;
      this.placedBlocks?.record(note.placement);
    }
    if (c.collection) {
      note.collection = collectionReport(c.collection, output);
      if (reserved) note.collection.protected_cells = reserved.count;
      if (c.exposedChoices) note.collection.exposed_choices = c.exposedChoices;
      if (c.dropSync) note.collection.drop_sync = c.dropSync;
      if (bot === this.bot && bot?.inventory) {
        const pickup = await awaitLastPickup(bot, before, note.collection, c.token.signal);
        if (pickup) note.collection.pickup = pickup;
      }
    }
    if (c.craft) {
      note.craft = craftReport(c.craft, output);
      if (converted) Object.assign(note.craft, { quantity: converted.quantity, per_run: converted.perRun });
      Object.assign(note.craft, materialEvidence(note.craft, before, getItemCraftingRecipes));
    }
    if (c.collection || c.craft) {
      note.changed = inventoryDelta(before, bot === this.bot && bot?.inventory ? inventory(bot) : null);
    }
    return note;
  }

  async perform(c) {
    const a=c.args,player=a.player??this.owner;
    const command = c.skill==='follow' ? `!followPlayer(${JSON.stringify(player)}, 3)`
      : c.skill==='come' ? `!goToPlayer(${JSON.stringify(player)}, 3)`
      : c.skill==='go_to' ? (a.player ? `!goToPlayer(${JSON.stringify(player)}, 3)`
        : `!goToCoordinates(${a.x}, ${a.y??this.bot.entity.position.y}, ${a.z}, 1)`)
      : c.skill==='give' ? `!givePlayer(${JSON.stringify(player)}, ${JSON.stringify(a.item)}, ${a.count})`
      : c.skill==='collect' ? `!collectBlocks(${JSON.stringify(a.block)}, ${a.count})`
      : c.skill==='craft' ? `!craftRecipe(${JSON.stringify(a.item)}, ${a.count})`
      : c.skill==='find' ? `!searchForBlock(${JSON.stringify(a.block)}, 64)` : null;
    if(!command)throw new Failed('unsupported_skill');
    // A system source bypasses upstream's user-forced-command shortcut; direct
    // controls are parsed by the native command executor without a second plan.
    return executeCommand(this.agent,command);
  }
}
