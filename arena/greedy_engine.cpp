// Move generation adapted from the supplied CSC engine audit source (398a0bd).
#include <algorithm>
#include <array>
#include <bit>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace scrabble {
constexpr int N = 15;
constexpr int center = 7;
constexpr uint32_t letters = (1u << 26) - 1;
constexpr std::array points{1, 3, 3, 2, 1, 4, 2, 4, 1, 8, 5, 1, 3,
                            1, 1, 3, 10, 1, 1, 1, 1, 4, 4, 8, 4, 10, 0};
constexpr std::array<std::string_view, N> premiums{
    "T..d...T...d..T", ".D...t...t...D.", "..D...d.d...D..", "d..D...d...D..d",
    "....D.....D....", ".t...t...t...t.", "..d...d.d...d..", "T..d...D...d..T",
    "..d...d.d...d..", ".t...t...t...t.", "....D.....D....", "d..D...d...D..d",
    "..D...d.d...D..", ".D...t...t...D.", "T..d...T...d..T"};

using Rack = std::array<int, 27>;
using Board = std::array<std::string, N>;
int letter(char c) { return c >= 'a' && c <= 'z' ? c - 'a' : c - 'A'; }
int tile(char c) { return c == '?' || (c >= 'a' && c <= 'z') ? 26 : letter(c); }
int value(char c) { return points[tile(c)]; }
bool inside(int p) { return p >= 0 && p < N; }

Rack rackOf(std::string_view tiles) {
    Rack rack{};
    for (char c : tiles) ++rack.at(tile(c));
    return rack;
}

struct Dictionary {
    struct Node {
        std::array<int, 26> next{};
        uint32_t mask = 0;
        bool word = false;
    };
    std::vector<Node> nodes{1};

    void add(std::string_view word) {
        if (word.size() < 2 || word.size() > N ||
            word.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZ") != word.npos) return;
        int state = 0;
        for (char c : word) {
            int l = letter(c);
            int next = nodes[state].next[l];
            if (!next) {
                next = static_cast<int>(nodes.size());
                nodes[state].next[l] = next;
                nodes[state].mask |= 1u << l;
                nodes.emplace_back();
            }
            state = next;
        }
        nodes[state].word = true;
    }
};

struct Move {
    char action = 'P';
    int row = 0, col = 0;
    bool horizontal = true;
    std::string tiles;
    int score = 0;
};

class Generator {
    struct Square {
        uint32_t mask = letters;
        int lm = 1, wm = 1, cross = 0;
        bool anchor = false, perpendicular = false;
    };
    const Dictionary &dict;
    const Board &board;
    Rack rack;
    Move best;
    std::array<Square, N> squares;
    std::array<char, N> line{};
    std::array<char, N> pattern{};
    int fixed = 0, start = 0;
    bool horizontal = true;

    char at(int row, int col) const {
        return inside(row) && inside(col) ? board[row][col] : '.';
    }

    void offer(int end, int score) {
        if (best.action == 'M' && score <= best.score) return;
        best = {'M', horizontal ? fixed : start, horizontal ? start : fixed,
                horizontal, std::string(pattern.data() + start, pattern.data() + end), score};
    }

    void prepare(int row, int col, int p, bool empty) {
        auto &sq = squares[p];
        sq = {};
        char premium = premiums[row][col];
        sq.wm = premium == 'D' ? 2 : premium == 'T' ? 3 : 1;
        sq.lm = premium == 'd' ? 2 : premium == 't' ? 3 : 1;
        if (line[p] != '.') {
            sq.anchor = true;
            return;
        }
        int dr = horizontal, dc = !horizontal;
        int r = row, c = col;
        while (at(r - dr, c - dc) != '.') {
            r -= dr;
            c -= dc;
        }
        int node = 0;
        bool valid = true;
        while (r != row || c != col) {
            char ch = at(r, c);
            sq.cross += value(ch);
            if (valid) {
                node = dict.nodes[node].next[letter(ch)];
                valid = node != 0;
            }
            r += dr;
            c += dc;
        }
        std::array<int, N> suffix{};
        int length = 0;
        for (r = row + dr, c = col + dc; at(r, c) != '.'; r += dr, c += dc) {
            char ch = at(r, c);
            suffix[length++] = letter(ch);
            sq.cross += value(ch);
        }
        sq.perpendicular = at(row - dr, col - dc) != '.' || length != 0;
        sq.anchor = sq.perpendicular || (empty && row == center && col == center);
        if (!sq.perpendicular) return;
        sq.mask = 0;
        if (!valid) return;
        for (uint32_t bits = dict.nodes[node].mask; bits; bits &= bits - 1) {
            int l = std::countr_zero(bits);
            int child = dict.nodes[node].next[l];
            for (int i = 0; i < length && child; ++i) child = dict.nodes[child].next[suffix[i]];
            if (child && dict.nodes[child].word) sq.mask |= 1u << l;
        }
    }

    void extend(int p, int node, int used, bool connected, int sum, int product, int crosses, uint32_t available) {
        if ((p == N || line[p] == '.') && used && connected && dict.nodes[node].word)
            offer(p, sum * product + crosses + (used == 7 ? 50 : 0));
        if (p == N) return;
        if (line[p] != '.') {
            int child = dict.nodes[node].next[letter(line[p])];
            if (!child) return;
            pattern[p] = '.';
            extend(p + 1, child, used, true, sum + value(line[p]), product, crosses, available);
            return;
        }
        const auto &sq = squares[p];
        const bool touches = connected || sq.anchor;
        uint32_t possible = dict.nodes[node].mask & sq.mask;
        for (uint32_t bits = possible & available; bits; bits &= bits - 1) {
            int l = std::countr_zero(bits);
            int scored = points[l] * sq.lm;
            pattern[p] = 'A' + l;
            --rack[l];
            extend(p + 1, dict.nodes[node].next[l], used + 1, touches, sum + scored, product * sq.wm,
                   crosses + (sq.perpendicular ? (sq.cross + scored) * sq.wm : 0), available & ~(rack[l] ? 0u : 1u << l));
            ++rack[l];
        }
        if (!rack[26]) return;
        --rack[26];
        for (uint32_t bits = possible; bits; bits &= bits - 1) {
            int l = std::countr_zero(bits);
            pattern[p] = 'a' + l;
            extend(p + 1, dict.nodes[node].next[l], used + 1, touches, sum, product * sq.wm,
                   crosses + (sq.perpendicular ? sq.cross * sq.wm : 0), available);
        }
        ++rack[26];
    }

public:
    Generator(const Dictionary &dict, const Board &board, Rack rack)
        : dict(dict), board(board), rack(rack) {}

    Move generate() {
        bool empty = std::all_of(board.begin(), board.end(), [](const std::string &row) {
            return row.find_first_not_of('.') == row.npos;
        });
        int size = 0;
        uint32_t available = 0;
        for (int l = 0; l < 27; ++l) {
            size += rack[l];
            if (l < 26 && rack[l]) available |= 1u << l;
        }
        for (horizontal = true;; horizontal = false) {
            for (fixed = 0; fixed < N; ++fixed) {
                if (empty && fixed != center) continue;
                for (int p = 0; p < N; ++p) {
                    const int r = horizontal ? fixed : p, c = horizontal ? p : fixed;
                    line[p] = board[r][c];
                    prepare(r, c, p, empty);
                }
                for (start = 0; start < N; ++start) {
                    if (start && line[start - 1] != '.') continue;
                    int anchor = start;
                    while (anchor < N && !squares[anchor].anchor && anchor - start < size) ++anchor;
                    if (anchor == N || !squares[anchor].anchor) continue;
                    if (anchor - start >= size && line[anchor] == '.') continue;
                    extend(start, 0, 0, false, 0, 1, 0, available);
                }
            }
            if (!horizontal || empty) break;
        }
        return best;
    }
};
} // namespace scrabble

int main(int argc, char **argv) {
    using namespace scrabble;
    try {
        if (argc != 2) throw std::runtime_error("usage: greedy_engine WORD_LIST");
        std::ifstream input(argv[1]);
        Dictionary dict;
        for (std::string word; input >> word;) dict.add(word);
        if (dict.nodes.size() == 1) throw std::runtime_error("empty or unreadable word list");
        for (int bag; std::cin >> bag;) {
            std::string rack, unseen;
            Board board;
            std::cin >> rack >> unseen;
            for (auto &row : board) std::cin >> row;
            const auto lettersOnly = [](const std::string &row) {
                return row.size() == N && row.find_first_not_of(".ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz") == row.npos;
            };
            if (!std::cin || !std::all_of(board.begin(), board.end(), lettersOnly) ||
                (rack != "-" && (rack.size() > 7 || rack.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZ?") != rack.npos)))
                throw std::runtime_error("invalid board or rack");
            const Move move = Generator(dict, board, rack == "-" ? Rack{} : rackOf(rack)).generate();
            std::cout << move.action << ' ' << move.row << ' ' << move.col << ' ' << (move.horizontal ? 'H' : 'V')
                      << ' ' << (move.tiles.empty() ? "-" : move.tiles) << ' ' << move.score << std::endl;
        }
    } catch (const std::exception &error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
