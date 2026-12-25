from pathlib import Path

from nate_e2a.outpath_generator import gen_outpath


def test_filename_tags_survive_a_directory_collision(tmp_path):
    # The directory gets a suffix on repeated runs. The album/artist never do.
    name = "René's Book -- 2022 -- 9780192803207.txt"
    album, folder = gen_outpath(tmp_path, name)
    assert album == "ReneSBook"
    Path(folder).mkdir()
    assert gen_outpath(tmp_path, name) == (album, folder + "-2")
