using System.Text;
using System.Text.RegularExpressions;

namespace ApiMigrator.Core;

/// <summary>
/// Obsolete <c>SerializationReader.ModVersions</c> ("Use Reader.Version methods/operators.") →
/// <c>SerializationReader.Version</c> (<c>VersionCollection</c>):
/// <list type="bullet">
/// <item><c>Reader.ModVersions[Mod.ID]</c> → <c>Reader.Version[Mod]</c> (indexer on <c>ModInfo</c>)</item>
/// <item><c>Reader.ModVersions["id"]</c> / <c>[idExpr]</c> → <c>Reader.Version["id"]</c>
/// (indexer on <c>ReadOnlySpan&lt;char&gt;</c>; a string converts implicitly)</item>
/// <item><c>Reader.ModVersions.TryGetValue(id, out v)</c> → <c>Reader.Version.TryGet(id, out v)</c></item>
/// <item><c>Reader.ModVersions.ContainsKey(id)</c> → <c>Reader.Version.TryGet(id, out _)</c></item>
/// </list>
/// Behaviour change of the indexer: the old dictionary threw <c>KeyNotFoundException</c> for a mod the save
/// does not know; <c>Version[...]</c> returns <c>Version.Zero</c>. Code that compares the result
/// (<c>&lt; new Version("0.1.0")</c>) then takes its migrate-from-old branch instead of failing the load.
/// Only receivers declared as <c>SerializationReader</c> in the same file are touched; other shapes
/// (enumerating the dictionary, <c>.Count</c>, <c>.Keys</c>) stay and are reported by <see cref="Scan"/>.
/// </summary>
public static class ModVersionsFixer
{
    public const string FixRuleName =
        "SerializationReader.ModVersions[…] → Reader.Version[…] (a mod missing from the save now reads Version.Zero; the old indexer threw)";

    public const string FixRuleNameTryGet =
        "SerializationReader.ModVersions.TryGetValue/ContainsKey → Reader.Version.TryGet";

    public const string HitMember = "XRL.World.SerializationReader.ModVersions";

    static readonly Regex ReaderDeclaration = new(
        @"\bSerializationReader\s+(?<name>[A-Za-z_]\w*)\b",
        RegexOptions.Compiled);

    static readonly Regex ModInfoDeclaration = new(
        @"\bModInfo\s+(?<name>[A-Za-z_]\w*)\b",
        RegexOptions.Compiled);

    static readonly Regex ModVersionsAccess = new(
        @"(?<![\w.])(?<recv>(?:this\.)?[A-Za-z_]\w*)\s*\.\s*ModVersions\b",
        RegexOptions.Compiled);

    // <ModInfo expression>.ID as the key
    static readonly Regex ModIdKey = new(
        @"^(?<mod>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\.ID$",
        RegexOptions.Compiled);

    public static (string Content, int IndexerEdits, int TryGetEdits) Fix(string content)
    {
        if (string.IsNullOrEmpty(content) || !content.Contains(".ModVersions", StringComparison.Ordinal))
            return (content, 0, 0);
        var readers = ReaderNames(content);
        if (readers.Count == 0)
            return (content, 0, 0);
        var modInfos = ModInfoDeclaration.Matches(content).Select(m => m.Groups["name"].Value)
            .ToHashSet(StringComparer.Ordinal);

        var sb = new StringBuilder(content.Length);
        var last = 0;
        int indexer = 0, tryGet = 0;
        foreach (Match m in ModVersionsAccess.Matches(content))
        {
            if (m.Index < last || !IsReader(m, readers) ||
                HitFilter.IsInsideComment(content, m.Index) ||
                HitFilter.IsInsideStringLiteral(content, m.Index))
                continue;

            var recv = m.Groups["recv"].Value;
            var after = CsText.SkipWsAndComments(content, m.Index + m.Length);
            if (after >= content.Length)
                continue;

            if (content[after] == '[')
            {
                if (!CsText.TryFindMatching(content, after, '[', ']', out var closeBracket))
                    continue;
                // An assignment target (never valid on the read-only dictionary anyway) is left alone.
                var next = CsText.SkipWsAndComments(content, closeBracket + 1);
                if (next < content.Length && content[next] == '=' &&
                    (next + 1 >= content.Length || content[next + 1] != '='))
                    continue;
                var key = content[(after + 1)..closeBracket].Trim();
                if (key.Length == 0)
                    continue;
                var modKey = ModIdKey.Match(key);
                // Version[ModInfo] only when the expression is plainly a ModInfo; Version[string] is right
                // for every string key, <mod>.ID included.
                var newKey = modKey.Success && LooksLikeModInfo(modKey.Groups["mod"].Value, modInfos)
                    ? modKey.Groups["mod"].Value
                    : key;
                sb.Append(content, last, m.Index - last);
                sb.Append(recv).Append(".Version[").Append(newKey).Append(']');
                last = closeBracket + 1;
                indexer++;
                continue;
            }

            if (content[after] != '.')
                continue;
            var nameStart = CsText.SkipWsAndComments(content, after + 1);
            var nameEnd = nameStart;
            while (nameEnd < content.Length && (char.IsLetterOrDigit(content[nameEnd]) || content[nameEnd] == '_'))
                nameEnd++;
            var method = content[nameStart..nameEnd];
            if (method is not ("TryGetValue" or "ContainsKey"))
                continue;
            var open = CallArgParser.FindCallOpenParen(content, nameEnd);
            if (open < 0 || !CallArgParser.TryParseArgumentList(content, open, out var args, out var close))
                continue;
            if (args.Any(a => a.Name is not null) || args.Count != (method == "TryGetValue" ? 2 : 1))
                continue;

            var id = args[0].Expression.Trim();
            var idAsMod = ModIdKey.Match(id);
            if (idAsMod.Success && LooksLikeModInfo(idAsMod.Groups["mod"].Value, modInfos))
                id = idAsMod.Groups["mod"].Value;
            sb.Append(content, last, m.Index - last);
            sb.Append(recv).Append(".Version.TryGet(").Append(id).Append(", ")
                .Append(method == "TryGetValue" ? args[1].Expression.Trim() : "out _").Append(')');
            last = close + 1;
            tryGet++;
        }

        if (indexer + tryGet == 0)
            return (content, 0, 0);
        sb.Append(content, last, content.Length - last);
        return (sb.ToString(), indexer, tryGet);
    }

    /// <summary>Uses of <c>reader.ModVersions</c> that <see cref="Fix"/> has no rewrite for.</summary>
    public static List<RemainingHit> Scan(string content)
    {
        var hits = new List<RemainingHit>();
        if (string.IsNullOrEmpty(content) || !content.Contains(".ModVersions", StringComparison.Ordinal))
            return hits;
        var readers = ReaderNames(content);
        if (readers.Count == 0)
            return hits;
        foreach (Match m in ModVersionsAccess.Matches(content))
        {
            if (!IsReader(m, readers) || HitFilter.IsInsideComment(content, m.Index) ||
                HitFilter.IsInsideStringLiteral(content, m.Index))
                continue;
            hits.Add(new RemainingHit
            {
                Line = CsText.GetLineNumber(content, m.Index),
                Member = HitMember,
                Message = "Use Reader.Version methods/operators.",
                Advice = "Reader.Version[mod] / Reader.Version[\"id\"] (Version.Zero when the save has no such mod), " +
                         "Reader.Version.TryGet(mod or id, out Version), Reader.Version.Minimum/Maximum(...). " +
                         "There is no public way to enumerate the saved mod versions.",
                NeedsManual = true,
                IsObsoleteApiMatch = true,
                Text = CsText.GetLineText(content, m.Index).Trim(),
            });
        }
        return hits;
    }

    static HashSet<string> ReaderNames(string content) =>
        ReaderDeclaration.Matches(content).Select(m => m.Groups["name"].Value).ToHashSet(StringComparer.Ordinal);

    static bool IsReader(Match m, HashSet<string> readers)
    {
        var recv = m.Groups["recv"].Value;
        if (recv.StartsWith("this.", StringComparison.Ordinal))
            recv = recv[5..];
        return readers.Contains(recv);
    }

    /// <summary>
    /// <c>Utils.ThisMod</c>, <c>ModManager.GetMod(...)</c> results kept in a <c>ModInfo</c> local, <c>mod</c>:
    /// a name declared as ModInfo in this file, or one that says "Mod" in its last segment.
    /// </summary>
    static bool LooksLikeModInfo(string expr, HashSet<string> declaredModInfos)
    {
        var leaf = expr.Contains('.') ? expr[(expr.LastIndexOf('.') + 1)..] : expr;
        return declaredModInfos.Contains(leaf) ||
               leaf.Contains("Mod", StringComparison.Ordinal) ||
               leaf is "mod";
    }
}
