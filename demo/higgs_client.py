"""Loads Higgs Audio v2 (Boson Higgs Audio 2 Community License) on the GPU and generates one line at a time, so the
editor knows exactly where every line starts. Used by narration.py and voice_test.py; runs on the GPU machine,
where the Higgs Audio code is checked out at HIGGS_HOME (default /cache/higgs-audio)."""
import json, os, sys
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
from dataclasses import asdict
import numpy as np, soundfile as sf, torch
HIGGS = os.environ.get("HIGGS_HOME", "/cache/higgs-audio")
sys.path.insert(0, HIGGS + "/examples"); sys.path.insert(0, HIGGS)
import generation as G
from boson_multimodal.data_types import ChatMLSample, Message, AudioContent
from boson_multimodal.dataset.chatml_dataset import ChatMLDatasetSample, prepare_chatml_sample
from boson_multimodal.model.higgs_audio.utils import revert_delay_pattern


def client():
    """The July 2025 revisions: both repos were later converted to the transformers format, which this code predates."""
    from huggingface_hub import snapshot_download
    dev = "cuda:0"
    tok = G.load_higgs_audio_tokenizer(snapshot_download("bosonai/higgs-audio-v2-tokenizer", revision="9d4988fbd4"), device=dev)
    model = snapshot_download("bosonai/higgs-audio-v2-generation-3B-base", revision="10840182ca")
    return G.HiggsAudioModelClient(model_path=model, audio_tokenizer=tok,
                                   device=dev, device_id=0, max_new_tokens=1536, use_static_kv_cache=1,
                                   kv_cache_lengths=[2048, 6144])


def turns(c, messages, audio_ids, chunks, temperature, seed):
    """The client's chunked generation, but returning each turn's waveform separately."""
    wavs, gen_ids, gen_msgs = [], [], []
    for text in chunks:
        gen_msgs.append(Message(role="user", content=text))
        toks, _, _, _ = prepare_chatml_sample(ChatMLSample(messages=messages + gen_msgs), c._tokenizer)
        toks.extend(c._tokenizer.encode("<|start_header_id|>assistant<|end_header_id|>\n\n", add_special_tokens=False))
        ctx = audio_ids + gen_ids
        sample = ChatMLDatasetSample(
            input_ids=torch.LongTensor(toks), label_ids=None,
            audio_ids_concat=torch.concat([e.cpu() for e in ctx], dim=1) if ctx else None,
            audio_ids_start=torch.cumsum(torch.tensor([0] + [e.shape[1] for e in ctx], dtype=torch.long), dim=0) if ctx else None,
            audio_waveforms_concat=None, audio_waveforms_start=None, audio_sample_rate=None, audio_speaker_indices=None)
        batch = {k: (v.contiguous().to(c._device) if isinstance(v, torch.Tensor) else v)
                 for k, v in asdict(c._collator([sample])).items()}
        c._prepare_kv_caches()
        out = c._model.generate(**batch, max_new_tokens=c._max_new_tokens, use_cache=True, do_sample=True,
                                temperature=temperature, top_k=50, top_p=0.95, past_key_values_buckets=c.kv_caches,
                                ras_win_len=7, ras_win_max_num_repeat=2, stop_strings=["<|end_of_text|>", "<|eot_id|>"],
                                tokenizer=c._tokenizer, seed=seed)
        ids = torch.concat([(revert_delay_pattern(e) if c._config.use_delay_pattern else e)
                            .clip(0, c._audio_tokenizer.codebook_size - 1)[:, 1:-1] for e in out[1]], dim=1)
        gen_ids.append(ids)
        gen_msgs.append(Message(role="assistant", content=AudioContent(audio_url="")))
        with torch.no_grad():
            wavs.append(c._audio_tokenizer.decode(ids.unsqueeze(0))[0, 0])
        del out, batch
        torch.cuda.empty_cache()
    return wavs
