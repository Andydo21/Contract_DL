# Kaggle notebook (GPU T4, a session WITHOUT the vLLM install from kaggle_notebook.py: vLLM swaps torch).
# QLoRA fine-tune of Qwen3-8B on finetune/data/*.jsonl. The result is a LoRA adapter (a few tens of MB), not a new
# model: vLLM serves it next to Qwen3-8B-AWQ under the name summary-skill, so the base model stays the same.
#
# Before running:
#   1. Upload ai_summary/tools/finetune/data/train.jsonl and dev.jsonl as a Kaggle Dataset and add it to this notebook.
#   2. Accelerator: GPU T4 (one is enough). Internet: ON.
#
# Cell 1 — install. Unsloth runs QLoRA on a T4 (fp16) with less memory and about twice the speed of plain PEFT.
# !pip install -q unsloth

# Cell 2 — data and model
import glob
import json
import random
import time

from unsloth import FastLanguageModel  # first: Unsloth patches transformers/trl when imported
from datasets import Dataset
from transformers import AutoTokenizer

BASE = 'unsloth/Qwen3-8B-unsloth-bnb-4bit'  # Qwen3-8B in 4-bit for training; served as Qwen/Qwen3-8B-AWQ
# Prompts are rendered with the served model's own chat template: Unsloth ships its own copy of the template, and a
# difference of even one token between training and serving weakens the adapter.
SERVED = AutoTokenizer.from_pretrained('Qwen/Qwen3-8B-AWQ')
ADAPTER = 'summary-skill-lora'               # the serving notebook names it summary-skill
# Prompts are one chunk (SUMMARY_CHUNK_CHARS) plus the schema answer; the median sample is ~1.5k tokens.
MAX_LEN = 4096
EPOCHS, LR = 1, 2e-4

train_path = glob.glob('/kaggle/input/**/train.jsonl', recursive=True)[0]
dev_path = glob.glob('/kaggle/input/**/dev.jsonl', recursive=True)[0]
model, tokenizer = FastLanguageModel.from_pretrained(BASE, max_seq_length=MAX_LEN, load_in_4bit=True, dtype=None)
model = FastLanguageModel.get_peft_model(model, r=16, lora_alpha=32, lora_dropout=0, bias='none',
    target_modules=['q_proj', 'k_proj', 'v_proj', 'o_proj', 'gate_proj', 'up_proj', 'down_proj'],
    use_gradient_checkpointing='unsloth', random_state=0)


def to_text(row):
    # Same template vLLM applies at serving time (chat_template_kwargs enable_thinking=False), so the
    # adapter learns exactly the token sequence it will be asked to continue; only the answer is learned.
    prompt = SERVED.apply_chat_template(row['prompt'], tokenize=False, add_generation_prompt=True, enable_thinking=False)
    return dict(prompt=prompt, completion=row['completion'] + tokenizer.eos_token)


def load(path):
    rows = [to_text(json.loads(line)) for line in open(path, encoding='utf-8')]
    kept = [r for r in rows if len(tokenizer(r['prompt'] + r['completion']).input_ids) <= MAX_LEN]
    print(f'{path}: {len(kept)}/{len(rows)} samples within {MAX_LEN} tokens')
    return kept


train, dev = load(train_path), load(dev_path)[:60]
random.Random(0).shuffle(train)

# Cell 3 — train (loss on the answer only)
from trl import SFTConfig, SFTTrainer

trainer = SFTTrainer(model=model, processing_class=tokenizer, train_dataset=Dataset.from_list(train),
    eval_dataset=Dataset.from_list(dev),
    args=SFTConfig(output_dir='/kaggle/working/checkpoints', max_length=MAX_LEN, completion_only_loss=True,
                   per_device_train_batch_size=1, gradient_accumulation_steps=8, num_train_epochs=EPOCHS,
                   learning_rate=LR, lr_scheduler_type='cosine', warmup_ratio=0.03, optim='adamw_8bit',
                   fp16=True, bf16=False, logging_steps=10, eval_strategy='steps', eval_steps=100,
                   per_device_eval_batch_size=1, save_strategy='no', report_to='none', seed=0))
started = time.time()
trainer.train()
print(f'trained in {(time.time() - started) / 60:.1f} min; dev loss {trainer.evaluate()["eval_loss"]:.4f}')

# Cell 4 — sanity check on dev prompts: the reply must be JSON with every schema key
FastLanguageModel.for_inference(model)
for row in [json.loads(line) for line in open(dev_path, encoding='utf-8')][:3]:
    prompt = SERVED.apply_chat_template(row['prompt'], tokenize=False, add_generation_prompt=True, enable_thinking=False)
    ids = tokenizer(prompt, return_tensors='pt', add_special_tokens=False).to('cuda')
    out = model.generate(**ids, max_new_tokens=1500, do_sample=False)
    reply = tokenizer.decode(out[0][ids.input_ids.shape[1]:], skip_special_tokens=True)
    try:
        parsed, expected = json.loads(reply), json.loads(row['completion'])
        same = sum(parsed.get(k) == v for k, v in expected.items())
        print(f'valid JSON, {same}/{len(expected)} fields identical to the label')
    except ValueError:
        print('INVALID JSON:', reply[:300])

# Cell 5 — save the adapter and zip it. Make a Kaggle Dataset named summary-skill-lora from the folder and add it as
# input of ai_summary/tools/kaggle_notebook.py: it is served as summary-skill. Compare it with the base model with
# `eval_summary.py --model summary-skill`, then set SUMMARY_MODEL_ID=summary-skill only if the golden set improves.
# Adapter files only: vLLM would load a tokenizer found in the folder (Unsloth's copy) for summary-skill requests.
model.save_pretrained(f'/kaggle/working/{ADAPTER}')
# !cd /kaggle/working && zip -qr summary-skill-lora.zip summary-skill-lora && ls -la summary-skill-lora.zip
