"""Two long contracts written like real ones: every clause different, key terms spread far apart and tied together by
cross-references ("theo Điều N"). Clause numbers are assigned from the order, so references always point right."""

PAD = {
    'dinh_nghia': ('Giải thích từ ngữ', [
        '"Công trình" là toàn bộ hệ thống thiết bị, phần mềm và hạng mục phụ trợ do Bên B cung cấp, lắp đặt theo Hợp đồng này.',
        '"Hồ sơ kỹ thuật" là bản vẽ, thuyết minh, danh mục vật tư và tài liệu hướng dẫn vận hành được hai bên ký xác nhận.',
        '"Ngày làm việc" là các ngày từ thứ Hai đến thứ Sáu, trừ ngày nghỉ lễ, Tết theo quy định của pháp luật lao động.',
        '"Biên bản bàn giao" là văn bản ghi nhận việc Bên B chuyển giao thiết bị, tài liệu và quyền sử dụng phần mềm cho Bên A.',
        '"Đại diện công trường" là người được mỗi bên cử bằng văn bản để điều phối công việc hằng ngày tại địa điểm lắp đặt.',
        'Các tiêu đề điều khoản chỉ nhằm thuận tiện tra cứu, không dùng để giải thích nội dung của Hợp đồng.']),
    'tieu_chuan': ('Tiêu chuẩn kỹ thuật và chất lượng', [
        'Thiết bị phải mới 100%, chưa qua sử dụng, sản xuất không sớm hơn năm 2025 và có chứng nhận xuất xứ, chứng nhận chất lượng của nhà sản xuất.',
        'Vật tư phụ trợ như cáp, máng, tủ điện phải đáp ứng tiêu chuẩn TCVN tương ứng hoặc tiêu chuẩn IEC có hiệu lực.',
        'Bên B lập kế hoạch kiểm soát chất lượng, trong đó nêu rõ các điểm dừng kiểm tra, người chịu trách nhiệm và biểu mẫu ghi chép.',
        'Bên A có quyền lấy mẫu vật tư để kiểm định tại đơn vị độc lập; chi phí kiểm định do bên có kết quả không đạt chịu.',
        'Mọi thay đổi về chủng loại, mã hiệu thiết bị so với Hồ sơ kỹ thuật phải được Bên A chấp thuận bằng văn bản trước khi thực hiện.']),
    'quyen_a': ('Quyền và nghĩa vụ của Bên A', [
        'Bên A bố trí mặt bằng, nguồn điện, nước thi công và lối ra vào cho người, phương tiện của Bên B trong giờ làm việc.',
        'Bên A cử cán bộ giám sát, kiểm tra tiến độ, chất lượng và có quyền yêu cầu Bên B làm lại hạng mục không đạt yêu cầu.',
        'Bên A cung cấp đầy đủ, kịp thời các thông tin về hạ tầng hiện hữu, sơ đồ mạng và quy định nội bộ liên quan đến an ninh.',
        'Bên A tổ chức nghiệm thu đúng hạn khi nhận được đề nghị hợp lệ của Bên B và không được trì hoãn không có lý do.',
        'Bên A có trách nhiệm bảo quản thiết bị đã nhận bàn giao, sử dụng đúng hướng dẫn vận hành do Bên B cung cấp.']),
    'quyen_b': ('Quyền và nghĩa vụ của Bên B', [
        'Bên B cung cấp, vận chuyển, lắp đặt, cài đặt và chạy thử toàn bộ thiết bị theo đúng Hồ sơ kỹ thuật đã được phê duyệt.',
        'Bên B chịu trách nhiệm về an toàn của người lao động, thiết bị, vật tư của mình cho đến khi bàn giao cho Bên A.',
        'Bên B đào tạo tối thiểu 10 cán bộ của Bên A về vận hành, giám sát và xử lý sự cố cơ bản, có tài liệu và bài kiểm tra cuối khóa.',
        'Bên B thu dọn, vệ sinh mặt bằng sau mỗi ngày làm việc và vận chuyển phế thải ra khỏi khu vực của Bên A.',
        'Bên B không được chuyển giao toàn bộ hoặc một phần nghĩa vụ cho bên thứ ba khi chưa có sự đồng ý bằng văn bản của Bên A.']),
    'nhan_su': ('Nhân sự thực hiện', [
        'Bên B bố trí một chỉ huy trưởng có ít nhất 5 năm kinh nghiệm trong lĩnh vực tương tự, có mặt thường xuyên tại công trường.',
        'Danh sách kỹ sư, kỹ thuật viên kèm chứng chỉ hành nghề được gửi cho Bên A ít nhất 05 ngày làm việc trước khi triển khai.',
        'Bên A có quyền yêu cầu thay thế nhân sự vi phạm nội quy, thiếu năng lực hoặc có hành vi không phù hợp tại nơi làm việc.',
        'Việc thay thế chỉ huy trưởng phải được Bên A chấp thuận; người thay thế phải có năng lực tương đương hoặc cao hơn.',
        'Nhân sự của Bên B phải đeo thẻ nhận diện và tuân thủ quy định ra vào, quy định phòng cháy chữa cháy của Bên A.']),
    'an_toan': ('An toàn lao động và vệ sinh môi trường', [
        'Bên B lập biện pháp an toàn cho từng hạng mục có nguy cơ cao như làm việc trên cao, đấu nối điện, nâng hạ thiết bị nặng.',
        'Người lao động của Bên B phải được huấn luyện an toàn và trang bị đầy đủ bảo hộ lao động phù hợp với công việc.',
        'Khi xảy ra tai nạn, Bên B phải sơ cứu, báo ngay cho Bên A và cơ quan có thẩm quyền, đồng thời lập biên bản sự việc.',
        'Bên B không được xả chất thải, dầu mỡ, hóa chất ra hệ thống thoát nước chung; chất thải nguy hại phải được thu gom riêng.',
        'Tiếng ồn, bụi phát sinh trong quá trình thi công phải được kiểm soát trong giới hạn cho phép theo quy chuẩn hiện hành.']),
    'bao_hiem': ('Bảo hiểm', [
        'Bên B mua bảo hiểm mọi rủi ro lắp đặt cho toàn bộ thiết bị trong thời gian từ khi vận chuyển đến khi bàn giao.',
        'Bên B mua bảo hiểm trách nhiệm đối với bên thứ ba với mức trách nhiệm tối thiểu 2.000.000.000 đồng cho mỗi sự cố.',
        'Bên B đóng bảo hiểm xã hội, bảo hiểm y tế và bảo hiểm tai nạn cho người lao động của mình theo quy định của pháp luật.',
        'Bản sao hợp đồng bảo hiểm và chứng từ nộp phí phải được gửi cho Bên A trước ngày khởi công.']),
    'bao_mat': ('Bảo mật thông tin', [
        'Mỗi bên giữ bí mật các thông tin kỹ thuật, tài chính, dữ liệu khách hàng mà mình biết được trong quá trình thực hiện Hợp đồng.',
        'Thông tin mật chỉ được tiết lộ cho nhân sự cần biết để thực hiện công việc và những người này phải cam kết bảo mật tương tự.',
        'Nghĩa vụ bảo mật không áp dụng với thông tin đã được công bố công khai không do lỗi của bên nhận, hoặc theo yêu cầu của cơ quan nhà nước.',
        'Nghĩa vụ bảo mật tiếp tục có hiệu lực trong 03 năm kể từ khi Hợp đồng chấm dứt.']),
    'so_huu_tri_tue': ('Quyền sở hữu trí tuệ', [
        'Bên B bảo đảm thiết bị, phần mềm cung cấp không vi phạm quyền sở hữu trí tuệ của bất kỳ bên thứ ba nào.',
        'Bên A được cấp quyền sử dụng vĩnh viễn, không độc quyền đối với phần mềm đi kèm thiết bị trong phạm vi hoạt động của mình.',
        'Tài liệu, mã nguồn cấu hình được xây dựng riêng cho Bên A thuộc quyền sở hữu của Bên A sau khi thanh toán đầy đủ.',
        'Nếu có khiếu nại về vi phạm quyền sở hữu trí tuệ, Bên B tự chịu trách nhiệm giải quyết và bồi thường thiệt hại phát sinh cho Bên A.']),
    'thay_doi': ('Thay đổi phạm vi công việc', [
        'Bên A có quyền yêu cầu bổ sung, giảm bớt khối lượng công việc trong phạm vi hợp lý bằng văn bản gửi Bên B.',
        'Trong 07 ngày làm việc kể từ khi nhận yêu cầu, Bên B gửi đề xuất về chi phí và thời gian phát sinh kèm căn cứ tính toán.',
        'Công việc phát sinh chỉ được thực hiện sau khi hai bên ký phụ lục hợp đồng; đơn giá áp dụng theo đơn giá trong Phụ lục 01 nếu có.',
        'Thay đổi do lỗi của Bên B không làm phát sinh chi phí hoặc kéo dài thời gian thực hiện.']),
    'bat_kha_khang': ('Sự kiện bất khả kháng', [
        'Sự kiện bất khả kháng là sự kiện xảy ra khách quan, không thể lường trước và không thể khắc phục được dù đã áp dụng mọi biện pháp cần thiết.',
        'Bên gặp sự kiện bất khả kháng phải thông báo cho bên kia trong vòng 05 ngày kể từ khi sự kiện xảy ra, kèm bằng chứng hợp lý.',
        'Thời gian thực hiện nghĩa vụ được kéo dài tương ứng với thời gian diễn ra sự kiện bất khả kháng và thời gian khắc phục hậu quả.',
        'Bên gặp sự kiện bất khả kháng không phải chịu phạt vi phạm hay bồi thường thiệt hại đối với nghĩa vụ bị ảnh hưởng.']),
    'tranh_chap': ('Giải quyết tranh chấp', [
        'Tranh chấp phát sinh từ Hợp đồng trước hết được giải quyết bằng thương lượng, hòa giải giữa hai bên.',
        'Nếu không thương lượng được trong 30 ngày, một bên có quyền đưa tranh chấp ra Tòa án nhân dân có thẩm quyền tại nơi Bên A có trụ sở.',
        'Trong thời gian giải quyết tranh chấp, các bên vẫn tiếp tục thực hiện các nghĩa vụ không liên quan đến nội dung tranh chấp.']),
    'thong_bao': ('Thông báo', [
        'Mọi thông báo theo Hợp đồng phải lập thành văn bản và gửi trực tiếp, qua bưu điện hoặc thư điện tử đến địa chỉ ghi ở phần đầu Hợp đồng.',
        'Thông báo gửi qua thư điện tử được coi là đã nhận khi bên gửi nhận được xác nhận đã đọc hoặc sau 01 ngày làm việc.',
        'Bên thay đổi địa chỉ liên lạc phải thông báo cho bên kia trong vòng 03 ngày làm việc; nếu không, thông báo gửi đến địa chỉ cũ vẫn có giá trị.']),
    'luat_ap_dung': ('Luật áp dụng và ngôn ngữ', [
        'Hợp đồng được điều chỉnh bởi pháp luật Việt Nam, bao gồm Bộ luật Dân sự 2015 và Luật Thương mại 2005.',
        'Hợp đồng được lập bằng tiếng Việt; bản dịch sang ngôn ngữ khác, nếu có, chỉ có giá trị tham khảo.',
        'Những vấn đề chưa được quy định trong Hợp đồng sẽ được áp dụng theo quy định của pháp luật hiện hành.']),
    # factory lease
    'bao_tri_xuong': ('Bảo trì, sửa chữa nhà xưởng', [
        'Bên cho thuê chịu trách nhiệm sửa chữa kết cấu chính gồm móng, cột, dầm, mái và hệ thống thoát nước mái.',
        'Bên thuê chịu trách nhiệm bảo trì thường xuyên phần nội thất, sàn, cửa và các thiết bị do mình lắp đặt.',
        'Khi phát hiện hư hỏng thuộc trách nhiệm của Bên cho thuê, Bên thuê thông báo bằng văn bản; Bên cho thuê phải khắc phục trong 15 ngày.',
        'Quá thời hạn trên mà Bên cho thuê không sửa chữa, Bên thuê được tự sửa chữa và khấu trừ chi phí hợp lý vào tiền thuê kỳ kế tiếp.',
        'Việc sửa chữa phải hạn chế tối đa ảnh hưởng đến hoạt động sản xuất của Bên thuê và được báo trước ít nhất 03 ngày.']),
    'pccc': ('Phòng cháy chữa cháy', [
        'Bên cho thuê bàn giao nhà xưởng đã được nghiệm thu về phòng cháy chữa cháy, có hệ thống báo cháy và chữa cháy tự động hoạt động bình thường.',
        'Bên thuê duy trì lối thoát nạn thông thoáng, không để hàng hóa che chắn bình chữa cháy và tủ điều khiển.',
        'Bên thuê tự trang bị thêm phương tiện chữa cháy phù hợp với loại hàng hóa, nguyên liệu dễ cháy mà mình lưu giữ.',
        'Hằng năm hai bên phối hợp tổ chức diễn tập phòng cháy chữa cháy và kiểm định hệ thống theo quy định.']),
    'moi_truong': ('Bảo vệ môi trường', [
        'Bên thuê chịu trách nhiệm xin giấy phép môi trường cho hoạt động sản xuất của mình nếu pháp luật yêu cầu.',
        'Nước thải sản xuất phải được xử lý đạt quy chuẩn trước khi đấu nối vào hệ thống thu gom của khu công nghiệp.',
        'Bên thuê ký hợp đồng thu gom chất thải rắn và chất thải nguy hại với đơn vị có chức năng.',
        'Mọi khoản phạt do vi phạm quy định về môi trường phát sinh từ hoạt động của bên nào thì bên đó tự chịu.']),
    'dien_nuoc': ('Điện, nước và dịch vụ tiện ích', [
        'Bên thuê thanh toán tiền điện, nước theo chỉ số đồng hồ riêng và đơn giá của đơn vị cung cấp.',
        'Phí dịch vụ hạ tầng khu công nghiệp do Bên thuê thanh toán trực tiếp cho công ty hạ tầng theo thông báo hằng quý.',
        'Bên cho thuê bảo đảm công suất trạm biến áp tối thiểu 1.500 kVA dành riêng cho nhà xưởng cho thuê.',
        'Việc nâng công suất điện theo nhu cầu của Bên thuê do Bên thuê chịu chi phí, Bên cho thuê hỗ trợ thủ tục.']),
    'cho_thue_lai': ('Cho thuê lại', [
        'Bên thuê chỉ được cho thuê lại một phần nhà xưởng khi có sự đồng ý bằng văn bản của Bên cho thuê.',
        'Diện tích cho thuê lại không vượt quá 30% tổng diện tích thuê và bên thuê lại phải hoạt động trong ngành nghề phù hợp.',
        'Bên thuê vẫn chịu trách nhiệm trước Bên cho thuê về mọi nghĩa vụ theo Hợp đồng này đối với phần diện tích cho thuê lại.']),
    'cai_tao': ('Cải tạo, lắp đặt thêm', [
        'Bên thuê được lắp đặt máy móc, vách ngăn, văn phòng tạm trong nhà xưởng sau khi gửi phương án cho Bên cho thuê.',
        'Mọi hạng mục làm thay đổi kết cấu chịu lực hoặc mặt đứng công trình phải được Bên cho thuê chấp thuận bằng văn bản.',
        'Khi trả nhà xưởng, Bên thuê tháo dỡ các hạng mục đã lắp đặt và khôi phục hiện trạng ban đầu, trừ hao mòn tự nhiên.',
        'Hạng mục cải tạo không tháo dỡ được thuộc sở hữu của Bên cho thuê mà không phải hoàn trả chi phí.']),
    'kiem_tra': ('Kiểm tra nhà xưởng', [
        'Bên cho thuê được vào kiểm tra hiện trạng nhà xưởng tối đa 02 lần mỗi năm, có báo trước ít nhất 02 ngày làm việc.',
        'Trường hợp khẩn cấp như cháy, rò rỉ, sự cố kết cấu, Bên cho thuê được vào ngay để xử lý và thông báo sau cho Bên thuê.',
        'Việc kiểm tra phải tuân thủ quy định an toàn, bảo mật sản xuất của Bên thuê.']),
    'thue_phi': ('Thuế và lệ phí', [
        'Thuế giá trị gia tăng đối với tiền thuê do Bên thuê chịu và được thể hiện trên hóa đơn của Bên cho thuê.',
        'Thuế sử dụng đất phi nông nghiệp và tiền thuê đất của khu đất do Bên cho thuê chịu.',
        'Lệ phí môn bài, thuế thu nhập doanh nghiệp và các khoản thuế phát sinh từ hoạt động kinh doanh của bên nào do bên đó chịu.']),
    'bien_hieu': ('Biển hiệu và quảng cáo', [
        'Bên thuê được treo biển hiệu tên doanh nghiệp tại cổng và mặt tiền nhà xưởng theo kích thước được Bên cho thuê chấp thuận.',
        'Chi phí làm biển, xin phép và tháo dỡ biển hiệu do Bên thuê chịu.',
        'Bên thuê không được dùng hình ảnh nhà xưởng cho mục đích quảng cáo khác ngoài hoạt động kinh doanh của mình.']),
}

KEY_A = {
    'doi_tuong': ('Đối tượng hợp đồng', [
        'Bên B cung cấp, lắp đặt và chuyển giao hệ thống camera giám sát và kiểm soát ra vào cho 03 nhà máy của Bên A tại Bắc Ninh, gồm 420 camera, 36 đầu ghi và phần mềm quản lý tập trung.',
        'Danh mục, số lượng, thông số kỹ thuật chi tiết của thiết bị nêu tại Phụ lục 01 là bộ phận không tách rời của Hợp đồng.']),
    'gia_tri': ('Giá trị hợp đồng', [
        'Tổng giá trị hợp đồng là 4.680.000.000 đồng (Bằng chữ: Bốn tỷ sáu trăm tám mươi triệu đồng), đã bao gồm thuế giá trị gia tăng.',
        'Giá trị trên là trọn gói, bao gồm chi phí thiết bị, vận chuyển, lắp đặt, chạy thử, đào tạo và bảo hành theo {warranty}.',
        'Giá trị hợp đồng không thay đổi trong suốt thời gian thực hiện, trừ trường hợp thay đổi phạm vi công việc theo {thay_doi}.']),
    'thanh_toan': ('Phương thức và tiến độ thanh toán', [
        'Đợt 1: Bên A tạm ứng 30% giá trị hợp đồng nêu tại {gia_tri} trong vòng 10 ngày làm việc kể từ ngày ký Hợp đồng và nhận được bảo lãnh tạm ứng.',
        'Đợt 2: Bên A thanh toán 60% giá trị hợp đồng nêu tại {gia_tri} trong vòng 15 ngày làm việc kể từ ngày ký biên bản nghiệm thu theo {nghiem_thu}.',
        'Đợt 3: 10% giá trị hợp đồng còn lại được thanh toán sau khi kết thúc thời hạn bảo hành quy định tại {warranty} hoặc khi Bên B nộp bảo lãnh bảo hành tương ứng.',
        'Thanh toán bằng chuyển khoản vào tài khoản của Bên B mở tại Ngân hàng TMCP Ngoại thương Việt Nam, chi nhánh Bắc Ninh.']),
    'tien_do': ('Thời gian thực hiện', [
        'Bên B hoàn thành việc cung cấp, lắp đặt và chạy thử toàn bộ hệ thống trong thời hạn 120 ngày kể từ ngày nhận được khoản tạm ứng Đợt 1 theo {thanh_toan}.',
        'Bên B nộp tiến độ chi tiết trong vòng 07 ngày kể từ ngày ký Hợp đồng; tiến độ này là căn cứ để xác định việc chậm trễ.']),
    'nghiem_thu': ('Nghiệm thu', [
        'Sau khi chạy thử liên tục 72 giờ không có lỗi nghiêm trọng, Bên B gửi đề nghị nghiệm thu kèm hồ sơ hoàn công.',
        'Trong vòng 05 ngày làm việc kể từ khi nhận đề nghị, hai bên tổ chức nghiệm thu và lập biên bản nghiệm thu.',
        'Nếu phát hiện lỗi, Bên B khắc phục trong 10 ngày và hai bên nghiệm thu lại; ngày nghiệm thu là ngày ký biên bản nghiệm thu đạt.']),
    'warranty': ('Bảo hành', [
        'Thời hạn bảo hành là 24 tháng kể từ ngày ký biên bản nghiệm thu theo {nghiem_thu}.',
        'Trong thời hạn bảo hành, Bên B có mặt trong vòng 24 giờ kể từ khi nhận thông báo sự cố và khắc phục trong 72 giờ.',
        'Thiết bị hỏng không sửa được phải được thay thế bằng thiết bị mới cùng chủng loại; thời hạn bảo hành của thiết bị thay thế tính lại từ đầu.']),
    'phat': ('Phạt vi phạm', [
        'Nếu Bên B chậm hoàn thành so với thời hạn quy định tại {tien_do}, Bên B chịu phạt 0,1% giá trị hợp đồng nêu tại {gia_tri} cho mỗi ngày chậm.',
        'Tổng mức phạt chậm tiến độ không vượt quá 8% giá trị hợp đồng nêu tại {gia_tri}.',
        'Nếu Bên A chậm thanh toán so với thời hạn tại {thanh_toan}, Bên A trả lãi chậm trả bằng 150% lãi suất cho vay ngắn hạn của Ngân hàng TMCP Ngoại thương Việt Nam trên số tiền chậm trả.']),
    'cham_dut': ('Chấm dứt hợp đồng', [
        'Bên A có quyền đơn phương chấm dứt Hợp đồng nếu Bên B chậm tiến độ quá 30 ngày so với thời hạn tại {tien_do} hoặc tổng tiền phạt đạt mức tối đa tại {phat}.',
        'Khi chấm dứt theo khoản trên, Bên B hoàn trả khoản tạm ứng nêu tại {thanh_toan} sau khi trừ giá trị khối lượng đã nghiệm thu, trong vòng 15 ngày.',
        'Bên B có quyền chấm dứt Hợp đồng nếu Bên A chậm thanh toán Đợt 2 quá 45 ngày và không khắc phục sau khi nhận thông báo.']),
    'hieu_luc': ('Hiệu lực hợp đồng', [
        'Hợp đồng có hiệu lực từ ngày 15/01/2026 và kết thúc khi các bên hoàn thành nghĩa vụ thanh toán và hết thời hạn bảo hành quy định tại {warranty}.',
        'Hợp đồng được lập thành 06 bản có giá trị pháp lý như nhau, mỗi bên giữ 03 bản.']),
}
ORDER_A = ['dinh_nghia', 'doi_tuong', 'gia_tri', 'thanh_toan', 'tieu_chuan', 'quyen_a', 'quyen_b', 'nhan_su', 'tien_do',
           'an_toan', 'nghiem_thu', 'bao_hiem', 'warranty', 'bao_mat', 'so_huu_tri_tue', 'thay_doi', 'phat',
           'bat_kha_khang', 'cham_dut', 'tranh_chap', 'thong_bao', 'luat_ap_dung', 'hieu_luc']
HEAD_A = ('CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\nĐộc lập - Tự do - Hạnh phúc\n\nHỢP ĐỒNG CUNG CẤP VÀ LẮP ĐẶT HỆ THỐNG CAMERA GIÁM SÁT\nSố: 18/2026/HĐ-CCLĐ\n\n'
          'Bên A (Bên mua): Công ty Cổ phần Điện tử Kinh Bắc, mã số thuế 2300456789, địa chỉ KCN Quế Võ, Bắc Ninh, đại diện: Ông Nguyễn Văn Hưng, Tổng Giám đốc.\n'
          'Bên B (Bên bán): Công ty TNHH Giải pháp An ninh Thăng Long, mã số thuế 0108765432, địa chỉ quận Cầu Giấy, Hà Nội, đại diện: Bà Trần Thu Trang, Giám đốc.\n'
          'Hai bên thống nhất ký kết Hợp đồng với các điều khoản sau:')
TAIL_A = ('PHỤ LỤC 02 – SỬA ĐỔI, BỔ SUNG HỢP ĐỒNG\nHai bên thống nhất sửa đổi {tien_do}: thời hạn thực hiện được điều chỉnh từ 120 ngày thành 150 ngày kể từ ngày nhận tạm ứng Đợt 1, '
          'do Bên A bổ sung hạng mục nhà máy số 3. Các nội dung khác giữ nguyên.')

KEY_B = {
    'doi_tuong': ('Đối tượng thuê', [
        'Bên cho thuê đồng ý cho Bên thuê thuê nhà xưởng số 5, diện tích sàn 6.000 m2, cùng khu đất 9.500 m2 tại lô C4, KCN Đình Vũ, Hải Phòng.',
        'Mục đích thuê: sản xuất, lắp ráp linh kiện điện tử và lưu kho thành phẩm; Bên thuê không được sử dụng vào mục đích khác.']),
    'thoi_han': ('Thời hạn thuê', [
        'Thời hạn thuê là 05 năm kể từ ngày bàn giao nhà xưởng theo {ban_giao}.',
        'Khi hết thời hạn, Bên thuê được ưu tiên gia hạn nếu gửi đề nghị ít nhất 06 tháng trước ngày hết hạn và không vi phạm nghĩa vụ thanh toán.']),
    'gia_thue': ('Giá thuê', [
        'Giá thuê là 95.000 đồng/m2/tháng, tương đương 570.000.000 đồng/tháng cho 6.000 m2, chưa bao gồm thuế giá trị gia tăng.',
        'Giá thuê nêu trên cố định trong 02 năm đầu; từ năm thứ ba, giá thuê tăng 5% mỗi năm so với giá thuê của năm liền trước.']),
    'thanh_toan_thue': ('Thanh toán tiền thuê', [
        'Tiền thuê được thanh toán theo quý, trả trước trong 10 ngày đầu tiên của mỗi quý, theo giá thuê quy định tại {gia_thue}.',
        'Kỳ thanh toán đầu tiên được thực hiện trong vòng 05 ngày làm việc kể từ ngày bàn giao theo {ban_giao}.']),
    'dat_coc': ('Tiền đặt cọc', [
        'Bên thuê đặt cọc số tiền tương đương 03 tháng tiền thuê theo giá thuê tại {gia_thue}, tức 1.710.000.000 đồng, trong vòng 07 ngày kể từ ngày ký Hợp đồng.',
        'Tiền đặt cọc được hoàn trả không tính lãi trong vòng 30 ngày kể từ khi Bên thuê trả lại nhà xưởng và hoàn thành nghĩa vụ thanh toán.',
        'Bên cho thuê được khấu trừ vào tiền đặt cọc các khoản tiền thuê chưa trả, chi phí sửa chữa hư hỏng do lỗi của Bên thuê.']),
    'ban_giao': ('Bàn giao nhà xưởng', [
        'Bên cho thuê bàn giao nhà xưởng cho Bên thuê vào ngày 01/04/2026, kèm biên bản ghi nhận hiện trạng, chỉ số điện nước và danh mục tài sản.',
        'Nếu Bên cho thuê chậm bàn giao, thời hạn thuê tại {thoi_han} được tính từ ngày bàn giao thực tế.']),
    'phat_thue': ('Phạt vi phạm và bồi thường', [
        'Nếu Bên thuê chậm thanh toán tiền thuê so với thời hạn tại {thanh_toan_thue}, Bên thuê chịu lãi chậm trả 0,05% trên số tiền chậm trả cho mỗi ngày chậm.',
        'Nếu Bên cho thuê chậm bàn giao quá 30 ngày so với ngày nêu tại {ban_giao}, Bên cho thuê chịu phạt bằng 01 tháng tiền thuê theo {gia_thue}.',
        'Bên vi phạm phải bồi thường toàn bộ thiệt hại thực tế phát sinh cho bên bị vi phạm theo quy định của pháp luật.']),
    'cham_dut_thue': ('Chấm dứt hợp đồng', [
        'Bên cho thuê có quyền đơn phương chấm dứt Hợp đồng nếu Bên thuê chậm thanh toán tiền thuê quá 60 ngày so với thời hạn tại {thanh_toan_thue}; khi đó Bên thuê mất toàn bộ tiền đặt cọc theo {dat_coc}.',
        'Bên thuê có quyền chấm dứt Hợp đồng trước hạn nếu báo trước ít nhất 06 tháng; trường hợp này Bên thuê mất khoản tiền đặt cọc nêu tại {dat_coc}.',
        'Nếu Bên cho thuê đơn phương chấm dứt trái quy định, Bên cho thuê hoàn trả tiền đặt cọc và phạt thêm một khoản bằng tiền đặt cọc.']),
    'tra_xuong': ('Trả lại nhà xưởng', [
        'Khi Hợp đồng chấm dứt, Bên thuê trả lại nhà xưởng trong vòng 30 ngày, khôi phục hiện trạng theo {cai_tao}.',
        'Hai bên lập biên bản đối chiếu hiện trạng với biên bản bàn giao tại {ban_giao} để xác định hư hỏng phải bồi thường.']),
    'hieu_luc_thue': ('Hiệu lực', [
        'Hợp đồng có hiệu lực kể từ ngày ký 10/03/2026 và chấm dứt khi hết thời hạn thuê tại {thoi_han} hoặc theo {cham_dut_thue}.',
        'Hợp đồng được lập thành 04 bản, mỗi bên giữ 02 bản có giá trị như nhau.']),
}
ORDER_B = ['dinh_nghia', 'doi_tuong', 'thoi_han', 'gia_thue', 'thanh_toan_thue', 'bao_tri_xuong', 'pccc', 'moi_truong',
           'dien_nuoc', 'dat_coc', 'cho_thue_lai', 'cai_tao', 'kiem_tra', 'thue_phi', 'bien_hieu', 'bao_hiem', 'an_toan',
           'ban_giao', 'bao_mat', 'thay_doi', 'phat_thue', 'bat_kha_khang', 'cham_dut_thue', 'tra_xuong', 'tranh_chap',
           'thong_bao', 'luat_ap_dung', 'hieu_luc_thue']
HEAD_B = ('CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\nĐộc lập - Tự do - Hạnh phúc\n\nHỢP ĐỒNG THUÊ NHÀ XƯỞNG\nSố: 07/2026/HĐTX\n\n'
          'Bên cho thuê: Công ty Cổ phần Hạ tầng Cảng Đình Vũ, mã số thuế 0201112233, địa chỉ KCN Đình Vũ, Hải Phòng, đại diện: Ông Lê Minh Quân, Giám đốc.\n'
          'Bên thuê: Công ty TNHH Linh kiện Sao Mai Việt Nam, mã số thuế 0202334455, địa chỉ quận Hải An, Hải Phòng, đại diện: Bà Phạm Ngọc Lan, Tổng Giám đốc.\n'
          'Hai bên thống nhất ký kết Hợp đồng thuê nhà xưởng với các điều khoản sau:')


def extra_points(key):
    """Longer clauses, like real ones: each pad clause gets a second paragraph of its own topic."""
    return []


def build(order, key, head, tail=''):
    clauses = {**PAD, **key}
    number = {name: i + 1 for i, name in enumerate(order)}
    ref = {name: f'Điều {n}' for name, n in number.items()}
    parts = [head]
    for name in order:
        title, points = clauses[name]
        body = '\n'.join(f'{k}. {p.format(**ref)}' for k, p in enumerate(points, 1))
        parts.append(f'Điều {number[name]}. {title}\n{body}')
    if tail:
        parts.append(tail.format(**ref))
    return '\n\n'.join(parts), ref


TEXT_A, REF_A = build(ORDER_A, KEY_A, HEAD_A, TAIL_A)
TEXT_B, REF_B = build(ORDER_B, KEY_B, HEAD_B)

if __name__ == '__main__':
    import sys
    sys.stdout.reconfigure(encoding='utf-8')
    for t, r in ((TEXT_A, REF_A), (TEXT_B, REF_B)):
        print(len(t), {k: v for k, v in r.items() if k in KEY_A or k in KEY_B})
